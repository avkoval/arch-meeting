// Talks to the board on this computer. The pairing code stays here: the Meet page never sees it.
const BROWSER = navigator.userAgent.includes('Firefox/') ? 'firefox' : 'chromium';
const ERRORS = {'wrong pairing code': 'Невірний код', 'sending is off on the board': 'Надсилання на дошці вимкнено'};

async function board(body) {
  const {port = 8790, code = ''} = await chrome.storage.local.get(['port', 'code']);
  let status, answer = null;
  if (!code) status = 'Введіть код з дошки';
  else try {
    const r = await fetch(`http://127.0.0.1:${port}/meet/extension`, {method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({...body, token: code, browser: BROWSER}), signal: AbortSignal.timeout(5000)});
    const data = await r.json();
    if (r.ok) { answer = data; status = body.left ? 'Дзвінок завершено' : `Підключено: ${body.meeting_code}`; }
    else status = ERRORS[data.error] || data.error;
  } catch { status = `Дошка не відповідає на порту ${port}`; }
  await chrome.storage.local.set({status});
  return answer;
}
chrome.runtime.onMessage.addListener((m, sender, reply) => {
  if (m.frame) chrome.tabs.sendMessage(sender.tab.id, m.frame).then(r => reply(r ?? null), () => reply(null));
  else board(m).then(reply);                                                    // m.frame: for the chat frame of the same tab
  return true;
});
