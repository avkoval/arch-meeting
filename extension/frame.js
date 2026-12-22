// Google Chat, only where it stands inside a Meet call: does what the Meet page asks. In a Google Chat tab of its own,
// in Gmail or in any other page this file does nothing.
(() => {
  const outer = location.ancestorOrigins ? location.ancestorOrigins[location.ancestorOrigins.length - 1]
    : document.referrer && new URL(document.referrer).origin;                  // Firefox has no ancestorOrigins
  if (window === top || outer !== 'https://meet.google.com') return;
  chrome.runtime.onMessage.addListener((m, _sender, reply) => {
    if (!MeetChat.box()) return false;                                         // another frame may have it
    if (m.do === 'state') reply('available');
    else if (m.do === 'send') { MeetChat.send(m.text, m.picture).then(reply); return true; }
    return false;
  });
})();
