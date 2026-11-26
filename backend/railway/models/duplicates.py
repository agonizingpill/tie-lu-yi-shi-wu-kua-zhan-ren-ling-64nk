from fastapi import HTTPException


REVIEW_FIELDS = """
    r.id, r.seal_id, r.peer_seal_id, r.train_no, r.found_on, r.score, r.state,
    r.detected_at, r.verified_by, r.verified_at,
    b.description AS seal_description, b.color AS seal_color, b.category AS seal_category,
    b.state AS seal_state, b.current_station AS seal_station, b.duplicate_hold AS seal_hold,
    p.description AS peer_description, p.color AS peer_color, p.category AS peer_category,
    p.state AS peer_state, p.current_station AS peer_station, p.duplicate_hold AS peer_hold
"""


def list_reviews(db):
    return db.execute(f"""
        SELECT {REVIEW_FIELDS}
        FROM duplicate_reviews r
        JOIN sealed_bags b ON b.seal_id = r.seal_id
        JOIN sealed_bags p ON p.seal_id = r.peer_seal_id
        ORDER BY (r.state <> 'pending'), r.detected_at DESC, r.id DESC
        LIMIT 200
    """).fetchall()


def get_review(db, review_id, *, lock=False):
    suffix = " FOR UPDATE OF r" if lock else ""
    review = db.execute(f"""
        SELECT {REVIEW_FIELDS}
        FROM duplicate_reviews r
        JOIN sealed_bags b ON b.seal_id = r.seal_id
        JOIN sealed_bags p ON p.seal_id = r.peer_seal_id
        WHERE r.id = %s{suffix}
    """, (review_id,)).fetchone()
    if not review:
        raise HTTPException(404, "未找到重复登记核验记录")
    return review
