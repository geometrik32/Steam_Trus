chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
  if (!message || message.type !== 'SH_FETCH_JSON' || typeof message.url !== 'string') {
    return false;
  }

  fetch(message.url)
    .then(async (res) => {
      if (!res.ok) {
        throw new Error('HTTP ' + res.status);
      }
      const data = await res.json();
      sendResponse({ ok: true, data });
    })
    .catch((err) => {
      sendResponse({ ok: false, error: err && err.message ? err.message : 'Fetch error' });
    });

  return true;
});
