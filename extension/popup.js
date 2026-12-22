const $ = id => document.getElementById(id);
const show = () => chrome.storage.local.get(['port', 'code', 'status']).then(s => {
  $('port').value ||= s.port || 8790; $('code').value ||= s.code || ''; $('status').textContent = s.status || '';
});
$('save').onclick = async () => {
  await chrome.storage.local.set({code: $('code').value.trim(), port: Number($('port').value) || 8790, status: 'Збережено'});
};
chrome.storage.onChanged.addListener(show);
show();
