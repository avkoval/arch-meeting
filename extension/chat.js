// The chat of the Meet page: what this file knows about Google's page is in one place, because it changes without
// notice. Labels are matched in English and Ukrainian.
const MeetChat = (() => {
  const CHAT = /chat|чат/i, BOX = /message|повідомлен/i, SEND = /send|надісл|відправ/i;
  const visible = el => el.getClientRects().length > 0;
  const label = el => [el.getAttribute('aria-label'), el.getAttribute('placeholder')].filter(Boolean).join(' ');
  const until = async (test, ms) => {
    for (let t = 0; t <= ms; t += 100) { const v = test(); if (v) return v; await new Promise(r => setTimeout(r, 100)); }
    return null;
  };
  const box = () => [...document.querySelectorAll('textarea')].find(el => visible(el) && BOX.test(label(el)));
  const open = b => b.getAttribute('aria-pressed') ?? b.getAttribute('aria-expanded');
  const toggle = () => [...document.querySelectorAll('button')].find(b => visible(b) && CHAT.test(label(b)) && open(b) !== null);
  const flat = s => s.replace(/\s+/g, ' ').trim();
  const shown = text => flat(document.body.innerText).split(flat(text).slice(0, 80)).length - 1;

  function sendButton(el) {
    for (let up = el.parentElement, n = 0; up && n < 12; up = up.parentElement, n++) {
      const b = [...up.querySelectorAll('button')].find(x => visible(x) && !x.disabled && SEND.test(label(x)) && BOX.test(label(x)));
      if (b) return b;
    }
    return null;
  }

  // null: not in a call (the lobby has no chat button); an open panel without a box is a chat closed to the host
  function state() {
    const t = toggle();
    if (box()) return 'available';
    return t ? open(t) === 'true' ? 'disabled' : 'available' : null;
  }

  async function send(text) {
    const t = toggle();
    if (!box() && t && open(t) === 'false') t.click();
    const el = await until(box, 5000);
    if (!el) return {error: 'chat box not found'};
    if (el.value.trim()) return {error: 'у полі чату є ваш незакінчений текст'};
    const before = shown(text);
    el.focus();
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set.call(el, text);
    el.dispatchEvent(new InputEvent('input', {bubbles: true, inputType: 'insertText', data: text}));
    const button = await until(() => sendButton(el), 3000);
    if (!button) return {error: 'send button not found; the text stands in the chat box'};
    button.click();
    if (await until(() => !el.value.trim() && shown(text) > before, 6000)) return {seen_in_chat: true};
    return {error: 'unknown: check the chat before sending again'};
  }
  return {state, send};
})();
