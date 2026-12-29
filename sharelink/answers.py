"""Per-item answers, built in: put `data-share-answer="ID"` on an empty element
in an HTML page and the reader gets "All good" / "I have a question" there.
Publishing or replacing the page registers the ids; the server adds WIDGET to /raw."""
from __future__ import annotations

from html.parser import HTMLParser

ATTR = "data-share-answer"


class _Finder(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.items: list[str] = []

    def handle_starttag(self, tag, attrs) -> None:
        self.items += [v or "" for k, v in attrs if k == ATTR]


def find_items(data: bytes) -> list[str]:
    if ATTR.encode() not in data:
        return []
    p = _Finder()
    p.feed(data.decode("utf-8", "replace"))
    return list(dict.fromkeys(p.items))


WIDGET = r"""
<style>
.sa{font:inherit;font-size:14px;line-height:1.35}.sa-r{display:flex;flex-wrap:wrap;gap:6px;align-items:center}
.sa button{font:inherit;color:inherit;background:#fff;border:1px solid #9fb0b8;border-radius:7px;padding:6px 11px;min-height:36px;cursor:pointer}
.sa button.sa-p{background:#1f5f7d;border-color:#1f5f7d;color:#fff}.sa button.sa-l{border:0;background:none;text-decoration:underline;padding:6px 4px}
.sa button:disabled{opacity:.55;cursor:default}.sa button:focus-visible,.sa textarea:focus-visible{outline:2px solid #1f5f7d;outline-offset:2px}
.sa textarea{display:block;box-sizing:border-box;width:100%;min-height:76px;margin:0 0 6px;padding:8px;font:inherit;font-size:16px;color:#17313f;background:#fff;border:1px solid #9fb0b8;border-radius:7px}
.sa-ok{color:#2b6b4a;font-weight:600}.sa-q{color:#8a5a00;font-weight:600}.sa-n{margin:2px 0 4px;overflow-wrap:anywhere}.sa-e{color:#a3261b;margin:4px 0 0}
@media(pointer:coarse){.sa button{min-height:44px}}
</style>
<script>
(function () {
  var els = [].slice.call(document.querySelectorAll('[data-share-answer]')), saved = {}, ui = {};
  function mk(tag, cls, text) { var n = document.createElement(tag); if (cls) n.className = cls; if (text) n.textContent = text; return n; }
  function draw(el) {
    var id = el.getAttribute('data-share-answer'), a = saved[id], s = ui[id] = ui[id] || {};
    var okText = el.getAttribute('data-ok-label') || 'All good', qText = el.getAttribute('data-question-label') || 'I have a question';
    el.textContent = '';
    var box = mk('div', 'sa'), row = mk('div', 'sa-r');
    function btn(text, cls, fn) { var b = mk('button', cls, text); b.type = 'button'; b.disabled = !!s.busy; b.onclick = fn; row.appendChild(b); return b; }
    function send(answer, note) { s.busy = true; s.err = ''; all(id); parent.postMessage({ type: 'share-answer', item: id, answer: answer, note: note || '' }, '*'); }
    if (s.open) {
      var t = mk('textarea'); t.maxLength = 500; t.value = s.draft || ''; t.disabled = !!s.busy;
      t.placeholder = 'What would you like to ask?'; t.setAttribute('aria-label', 'Your question');
      t.oninput = function () { s.draft = t.value; s.err = ''; var w = box.querySelector('.sa-e'); if (w) w.remove(); }; box.appendChild(t);
      btn(s.busy ? 'Sending…' : 'Send', 'sa-p', function () {
        if (!(s.draft || '').trim()) { s.err = 'Write your question first.'; return all(id); }
        send('question', s.draft);
      });
      btn('Cancel', 'sa-l', function () { s.open = false; s.err = ''; all(id); });
      if (s.focus) { s.focus = false; setTimeout(function () { t.focus(); }, 0); }
    } else {
      var ask = function () { s.open = true; s.focus = true; s.err = ''; all(id); };
      if (a && a.answer === 'ok') {
        row.appendChild(mk('span', 'sa-ok', '✓ ' + okText)); btn('Undo', 'sa-l', function () { send('clear'); });
      } else if (a) {
        box.appendChild(mk('div', 'sa-q', 'Question sent')); box.appendChild(mk('div', 'sa-n', '“' + a.note + '”'));
        btn(okText + ' now', '', function () { send('ok'); }); btn('Ask another', 'sa-l', ask);
      } else { btn(okText, '', function () { send('ok'); }); btn(qText, '', ask); }
    }
    box.appendChild(row);
    if (s.err) { var e = mk('div', 'sa-e', s.err); e.setAttribute('role', 'alert'); box.appendChild(e); }
    el.appendChild(box);
  }
  function all(id) { els.forEach(function (el) { if (!id || el.getAttribute('data-share-answer') === id) draw(el); }); }
  window.addEventListener('message', function (e) {
    var d = e.data; if (e.source !== parent || !d) return;
    if (d.type === 'share-answers-result') { saved = d.answers || {}; all(); }
    if (d.type === 'share-answer-result') {
      var s = ui[d.item] = ui[d.item] || {}; s.busy = false; saved = d.answers || saved;
      if (d.ok) { s.open = false; s.draft = ''; s.err = ''; } else s.err = d.error || 'Could not send. Please try again.';
      all(d.item);
    }
  });
  parent.postMessage({ type: 'share-answers' }, '*');
})();
</script>
""".encode()
