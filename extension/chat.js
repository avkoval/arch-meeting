// The chat box of this document: what these files know about Google's pages is in one place, because it changes without
// notice. Meet's own chat is a textarea; continuous chat is Google Chat in a frame, with an editable element. Labels
// are matched in English and Ukrainian.
const MeetChat = (() => {
  const BOX = /message|повідомлен|history is|історі/i, SEND = /send|надісл|відправ/i, MESSAGE = /message|повідомлен/i;
  const visible = el => el.getClientRects().length > 0;
  const label = el => [el.getAttribute('aria-label'), el.getAttribute('placeholder'), el.getAttribute('data-placeholder')].filter(Boolean).join(' ');
  const until = async (test, ms) => {
    for (let t = 0; t <= ms; t += 100) { const v = test(); if (v) return v; await new Promise(r => setTimeout(r, 100)); }
    return null;
  };
  function box() {
    const all = [...document.querySelectorAll('textarea, [contenteditable="true"]')].filter(visible);
    return all.find(el => BOX.test(label(el))) || (window !== top && all.length === 1 ? all[0] : undefined);
  }
  const flat = s => s.replace(/\s+/g, ' ').trim();
  const content = el => flat(el.value ?? el.textContent);
  const shown = text => flat(document.body.innerText).split(flat(text).slice(0, 80)).length - 1;

  function sendButton(el) {
    for (let up = el.parentElement, n = 0; up && n < 12; up = up.parentElement, n++) {
      const b = [...up.querySelectorAll('button, [role="button"]')].find(x => visible(x) && !x.disabled
        && x.getAttribute('aria-disabled') !== 'true' && SEND.test(label(x)) && MESSAGE.test(label(x)));
      if (b) return b;
    }
    return null;
  }

  async function send(text) {
    const el = box();
    if (!el) return {error: 'chat box not found'};
    if (content(el)) return {error: 'у полі чату є ваш незакінчений текст'};
    const before = shown(text);
    el.focus();
    if (el.tagName === 'TEXTAREA') {
      Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set.call(el, text);
      el.dispatchEvent(new InputEvent('input', {bubbles: true, inputType: 'insertText', data: text}));
    } else document.execCommand('insertText', false, text);
    if (!await until(() => content(el), 1000)) return {error: 'the text did not get into the chat box'};
    const button = await until(() => sendButton(el), 3000);
    if (!button) return {error: 'send button not found; the text stands in the chat box'};
    button.click();
    if (await until(() => !content(el) && shown(text) > before, 6000)) return {seen_in_chat: true};
    return {error: 'unknown: check the chat before sending again'};
  }
  return {box, send, visible, label, until};
})();
