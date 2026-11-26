import {api} from '../api.js';
import {pageTitle} from '../components/layout.js';
import {status} from '../components/status.js';
import {DUPLICATE_VERDICTS} from '../enums.js';
import {dateTime, escape, station} from '../format.js';
import {formAction, showMessage} from '../forms.js';
import {store} from '../store.js';

function pairTicket(review, mayAdjudicate) {
  const voided = review.seal_state === 'voided' ? review.seal_id
    : review.peer_state === 'voided' ? review.peer_seal_id : null;
  const sides = [
    [review.seal_id, review.seal_description, review.seal_color, review.seal_category, review.seal_state, review.seal_station, review.seal_hold],
    [review.peer_seal_id, review.peer_description, review.peer_color, review.peer_category, review.peer_state, review.peer_station, review.peer_hold],
  ].map(([seal, description, color, category, state, current, hold]) => {
    const tags = validateTags(state, hold, voided === seal);
    return `<div class="dup-side"><strong class="mono">${escape(seal)}</strong>
      <small>${escape(category + ' · ' + color)} · ${escape(station(current))}</small>
      <small>${escape(description)}</small>
      <p>${status(state)}${tags}</p></div>`;
  });
  const verdict = mayAdjudicate && review.state === 'pending'
    ? `<form class="row-toolbar" data-review="${review.id}">
        <label>裁定<select name="verdict">${Object.entries(DUPLICATE_VERDICTS).map(([value, label]) =>
          '<option value="' + value + '">' + label + '</option>').join('')}</select></label>
        <label>注销封签<input name="void_seal" placeholder="默认新登封签"></label>
        <button type="submit">逐对核实</button></form>` : '';
  return `<article class="dup-ticket">
    <div class="recall-head"><div><span class="stamp">核验 #${review.id}</span>
      <p class="muted mono">${escape(review.train_no)} · ${escape(review.found_on)} · 相似度 ${Math.round(review.score * 100)}%</p></div>
      ${status(review.state)}</div>
    <div class="dup-pair">${sides.join('')}</div>
    ${voided ? '<p class="muted">已注销 <b class="mono">' + escape(voided) + '</b></p>' : ''}
    ${review.state !== 'pending' && review.verified_at
      ? '<small class="muted">' + escape(dateTime(review.verified_at)) + ' 由 ' + escape(review.verified_by || '') + ' 裁定</small>' : ''}
    ${verdict}<div data-message></div></article>`;
}

function validateTags(state, hold, isVoided) {
  const parts = [];
  if (hold) parts.push(' <span class="state" data-state="queued">暂不参加找物</span>');
  if (state === 'released') parts.push(' <span class="state" data-state="released">旧袋照常办理</span>');
  if (isVoided) parts.push(' <span class="state" data-state="voided">空挂注销</span>');
  return parts.join('');
}

export async function duplicates(main) {
  const mayAdjudicate = store.user.role === 'dispatcher';
  main.innerHTML = pageTitle('VERIFY / 复核', '重复登记核验', '同车次同日拾获的封袋按公开描述比对。区段调度逐对核实，同一件注销空挂封签，两件须待疑点核清。')
    + `<div class="dup-list"><section class="panel"><h2>待核与已裁</h2><p class="muted">已放行的旧袋不参与判疑，照常办理；空挂封签若已办认领，本对继续待核。</p>
      <div id="dup-message"></div><div id="dup-body"><p class="empty">正在读取核验记录…</p></div></section></div>`;
  const body = main.querySelector('#dup-body');
  const message = main.querySelector('#dup-message');
  async function refresh() {
    const rows = await api.duplicates();
    body.innerHTML = rows.length ? rows.map(review => pairTicket(review, mayAdjudicate)).join('')
      : '<p class="empty">当前没有重复登记疑点。</p>';
    body.querySelectorAll('form[data-review]').forEach(form => {
      const output = form.parentElement.querySelector('[data-message]');
      formAction(form, output, async values => {
        const payload = {verdict: values.verdict};
        if (values.void_seal) payload.void_seal = values.void_seal;
        const result = await api.adjudicate(Number(form.dataset.review), payload);
        await refresh();
        showMessage(message, result.state === 'same_item'
          ? '核验已裁定为同一件' + (result.voided_seal ? '，空挂封签 ' + result.voided_seal + ' 已注销。' : '，该对封签已完成核验。')
          : result.state === 'two_items'
            ? '核验已裁定为两件，其余疑点核清前暂不放行。'
            : '该对封签已完成核验。');
      });
    });
  }
  await refresh();
}
