// While the host is in a call, asks the board for the next message, types it into the chat and reports the result.
(async () => {
  const code = () => (location.pathname.match(/^\/([a-z]{3}-[a-z]{4}-[a-z]{3})$/) || [])[1];
  const ask = body => chrome.runtime.sendMessage(body).catch(() => null);      // null: the board is not there
  let linked = null;
  addEventListener('pagehide', () => linked && ask({meeting_code: linked, left: true}));
  for (;;) {
    const chat = MeetChat.state(), call = chat && code();                      // Meet changes the address by itself
    let answer = null;
    if (call) {
      answer = await ask({meeting_code: call, chat});
      if (answer) linked = call;
      if (answer && answer.message) {
        const result = await MeetChat.send(answer.message.text);
        await ask({meeting_code: call, chat: MeetChat.state() || chat, result: {message: answer.message.id, ...result}});
      }
    } else if (linked) {
      await ask({meeting_code: linked, left: true});
      linked = null;
    }
    await new Promise(r => setTimeout(r, call && !answer ? 5000 : 1000));
  }
})();
