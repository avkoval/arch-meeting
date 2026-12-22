// While the host is in a call, asks the board for the next message, has it typed into the chat and reports the result.
(async () => {
  const code = () => (location.pathname.match(/^\/([a-z]{3}-[a-z]{4}-[a-z]{3})$/) || [])[1];
  const ask = body => chrome.runtime.sendMessage(body).catch(() => null);      // null: the board is not there
  const frame = m => ask({frame: m});                                          // null: no chat frame with a box
  const pressed = b => b.getAttribute('aria-pressed') ?? b.getAttribute('aria-expanded');
  const toggle = () => [...document.querySelectorAll('button')].find(b => MeetChat.visible(b)
    && /chat|чат/i.test(MeetChat.label(b)) && pressed(b) !== null);

  // null: not in a call (the lobby has no chat button); an open panel without a box: closed to the host, or loading
  async function state() {
    const t = toggle();
    if (MeetChat.box()) return 'available';
    if (!t) return null;
    return pressed(t) === 'false' ? 'available' : await frame({do: 'state'}) || 'disabled';
  }
  async function send(text) {
    const t = toggle();
    if (!MeetChat.box() && t && pressed(t) === 'false') t.click();
    for (let i = 0; i < 20; i++) {                                             // the panel or its frame may be loading
      if (MeetChat.box()) return MeetChat.send(text);
      if (await frame({do: 'state'})) return await frame({do: 'send', text}) || {error: 'unknown: check the chat before sending again'};
      await new Promise(r => setTimeout(r, 400));
    }
    return {error: 'chat box not found'};
  }

  let linked = null;
  addEventListener('pagehide', () => linked && ask({meeting_code: linked, left: true}));
  for (;;) {
    const chat = await state(), call = chat && code();                         // Meet changes the address by itself
    let answer = null;
    if (call) {
      answer = await ask({meeting_code: call, chat});
      if (answer) linked = call;
      if (answer && answer.message) {
        const result = await send(answer.message.text);
        await ask({meeting_code: call, chat: await state() || chat, result: {message: answer.message.id, ...result}});
      }
    } else if (linked) {
      await ask({meeting_code: linked, left: true});
      linked = null;
    }
    await new Promise(r => setTimeout(r, call && !answer ? 5000 : 1000));
  }
})();
