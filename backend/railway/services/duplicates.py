from fastapi import HTTPException

from railway.db import connect
from railway.enums import BagState, DuplicateState, DuplicateVerdict
from railway.models.duplicates import get_review
from railway.models.ledger import append_event
from railway.models.seals import find_bag
from railway.services.encoding import DUPLICATE_SIMILARITY, description_similarity


def screen_new_seal(db, bag, user):
    """Compare a freshly registered seal against same-train, same-day seals.

    The caller already holds the per-train/per-day advisory lock, so two stations
    submitting the same found receipt at the same moment still see each other.
    Only the new seal is held out of search: existing seals (including ones that
    are already released) keep being handled as usual. Returns True when the new
    seal now has at least one pending duplicate review.
    """
    peers = db.execute("""
        SELECT seal_id, description, state
        FROM sealed_bags
        WHERE train_no = %s AND found_on = %s AND seal_id <> %s AND state <> 'voided'
        ORDER BY seal_id
    """, (bag["train_no"], bag["found_on"], bag["seal_id"])).fetchall()
    held = False
    for peer in peers:
        score, shared = description_similarity(bag["description"], peer["description"])
        if score < DUPLICATE_SIMILARITY:
            continue
        inserted = db.execute("""
            INSERT INTO duplicate_reviews (seal_id, peer_seal_id, train_no, found_on, score)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (seal_id, peer_seal_id) DO NOTHING
            RETURNING id
        """, (bag["seal_id"], peer["seal_id"], bag["train_no"], bag["found_on"], score)).fetchone()
        if inserted:
            held = True
            sample = "、".join(sorted(shared)[:4]) or "描述整体相近"
            append_event(db, bag["seal_id"], user["email"], "duplicate_detected",
                         f"核验 {inserted['id']}：与封签 {peer['seal_id']} 同车次同日相似度 "
                         f"{score:.2f}（{sample}），暂停参加查找")
    if held:
        db.execute("UPDATE sealed_bags SET duplicate_hold = true WHERE seal_id = %s", (bag["seal_id"],))
    return held


def _pending_count(db, seal_id):
    return db.execute("""
        SELECT count(*) AS total FROM duplicate_reviews
        WHERE state = 'pending' AND (seal_id = %s OR peer_seal_id = %s)
    """, (seal_id, seal_id)).fetchone()["total"]


def _release_if_no_doubt(db, seal_id, actor, review_id):
    """Clear the duplicate hold once no pending reviews touch this seal."""
    bag = find_bag(db, seal_id, lock=True)
    if bag["state"] in (BagState.RELEASED, BagState.VOIDED):
        return
    remaining = _pending_count(db, seal_id)
    if remaining:
        if bag["duplicate_hold"]:
            append_event(db, seal_id, actor, "duplicate_hold_remaining",
                         f"核验 {review_id} 后仍有 {remaining} 项疑点待核，暂不放行")
        return
    if bag["duplicate_hold"]:
        db.execute("UPDATE sealed_bags SET duplicate_hold = false WHERE seal_id = %s", (seal_id,))
        append_event(db, seal_id, actor, "duplicate_cleared",
                     f"核验 {review_id} 后已无待核疑点，恢复参加查找与办理")


def _result(db, review):
    pair = (review["seal_id"], review["peer_seal_id"])
    voided = None
    if review["state"] == DuplicateState.SAME_ITEM:
        # Re-read with a fresh statement: a joined row from the locking SELECT can
        # still show the pre-adjudication state to a concurrent retry.
        states = {row["seal_id"]: row["state"] for row in db.execute(
            "SELECT seal_id, state FROM sealed_bags WHERE seal_id = ANY(%s)", (list(pair),))}
        if states.get(pair[0]) == BagState.VOIDED:
            voided = pair[0]
        elif states.get(pair[1]) == BagState.VOIDED:
            voided = pair[1]
    return {
        "id": review["id"], "state": review["state"],
        "seal_id": pair[0], "peer_seal_id": pair[1],
        "score": review["score"], "voided_seal": voided,
        "verified_by": review["verified_by"], "verified_at": review["verified_at"],
    }


def verify_review(review_id, body, user):
    with connect() as db:
        review = get_review(db, review_id, lock=True)
        if review["state"] != DuplicateState.PENDING:
            # A retried request (for example after a dropped connection) must not
            # append another adjudication or spawn a new review.
            return _result(db, review)

        pair = (review["seal_id"], review["peer_seal_id"])
        if body.verdict == DuplicateVerdict.SAME_ITEM:
            void_seal = body.void_seal or review["seal_id"]
            if void_seal not in pair:
                raise HTTPException(400, "注销封签必须属于本对封袋")
            survivor = pair[1] if void_seal == pair[0] else pair[0]
            bag = find_bag(db, void_seal, lock=True)
            if bag["state"] in (BagState.RELEASED, BagState.VOIDED):
                raise HTTPException(409, "拟注销的封签已交付或已注销，无法再注销")
            if db.execute("SELECT 1 FROM claims WHERE seal_id = %s", (void_seal,)).fetchone():
                # The empty seal already carries a claim: keep the pair pending
                # instead of voiding it and stranding the claim.
                raise HTTPException(409, "空挂封签已办认领，本对继续待核")
            db.execute("""
                UPDATE duplicate_reviews SET state = 'same_item', verified_by = %s, verified_at = now()
                WHERE id = %s
            """, (user["email"], review_id))
            db.execute("UPDATE sealed_bags SET state = 'voided', duplicate_hold = false WHERE seal_id = %s",
                       (void_seal,))
            append_event(db, void_seal, user["email"], "duplicate_voided",
                         f"核验 {review_id}：与封签 {survivor} 为同一件，空挂封签注销")
            append_event(db, survivor, user["email"], "duplicate_same_item",
                         f"核验 {review_id}：与封签 {void_seal} 为同一件，本封袋继续办理")
            _moot_other_reviews(db, void_seal, review_id, user["email"])
            _release_if_no_doubt(db, survivor, user["email"], review_id)
            return _result(db, get_review(db, review_id))

        if body.void_seal:
            raise HTTPException(400, "核实为两件时无需指定注销封签")
        db.execute("""
            UPDATE duplicate_reviews SET state = 'two_items', verified_by = %s, verified_at = now()
            WHERE id = %s
        """, (user["email"], review_id))
        for seal_id in pair:
            other = pair[1] if seal_id == pair[0] else pair[0]
            bag = find_bag(db, seal_id)
            if bag["state"] in (BagState.RELEASED, BagState.VOIDED):
                continue
            append_event(db, seal_id, user["email"], "duplicate_two_items",
                         f"核验 {review_id}：与封签 {other} 确为两件，等待其余疑点核清")
        for seal_id in pair:
            _release_if_no_doubt(db, seal_id, user["email"], review_id)
        return _result(db, get_review(db, review_id))


def _moot_other_reviews(db, void_seal, resolved_id, actor):
    """Close other pending doubts that involve a seal we just voided.

    Those pairs can no longer be adjudicated (the empty seal is gone), so they
    are recorded as moot rather than left blocking the survivors forever.
    """
    others = db.execute("""
        SELECT id, seal_id, peer_seal_id FROM duplicate_reviews
        WHERE state = 'pending' AND id <> %s AND (seal_id = %s OR peer_seal_id = %s)
    """, (resolved_id, void_seal, void_seal)).fetchall()
    for other in others:
        survivor = other["peer_seal_id"] if other["seal_id"] == void_seal else other["seal_id"]
        db.execute("""
            UPDATE duplicate_reviews SET state = 'moot', verified_by = %s, verified_at = now()
            WHERE id = %s
        """, (actor, other["id"]))
        bag = find_bag(db, survivor, lock=True)
        if bag["state"] not in (BagState.RELEASED, BagState.VOIDED):
            append_event(db, survivor, actor, "duplicate_doubt_closed",
                         f"核验 {other['id']}：对方封签 {void_seal} 已按同一件注销，本疑点结案")
            _release_if_no_doubt(db, survivor, actor, other["id"])
