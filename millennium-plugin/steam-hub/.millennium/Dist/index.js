(function () {
  'use strict';

  const SERVER_URL = 'https://steam.aat-terra.ru';
  let voiceoversByApp = new Map();
  let lastFetchTs = 0;

  async function loadVoiceoversMap(force = false) {
    if (!force && voiceoversByApp.size > 0 && Date.now() - lastFetchTs < 6 * 3600 * 1000) {
      return voiceoversByApp;
    }
    try {
      const res = await fetch(`${SERVER_URL}/api/voiceovers`);
      if (!res.ok) return voiceoversByApp;
      const list = await res.json();
      const map = new Map();
      for (const item of list) {
        if (!item.steam_appid || item.steam_appid <= 0) continue;
        if (!map.has(item.steam_appid)) map.set(item.steam_appid, []);
        map.get(item.steam_appid).push(item);
      }
      voiceoversByApp = map;
      lastFetchTs = Date.now();
    } catch (_) {}
    return voiceoversByApp;
  }

  // --- 1. Автообновление двух коллекций: «Русская озвучка» и «Фанатская озвучка» ---
  async function syncCollectionByName(collectionName, targetAppIds) {
    const cs = window.collectionStore;
    if (!cs || !cs.userCollections || !targetAppIds.length) return;

    const existing = cs.userCollections.find(
      (c) => c && c.strName && c.strName.toLowerCase() === collectionName.toLowerCase()
    );

    if (!existing) {
      if (typeof cs.NewUnsavedCollection === 'function') {
        try {
          const col = cs.NewUnsavedCollection(collectionName, undefined, targetAppIds);
          if (col && typeof col.Save === 'function') {
            await col.Save();
          }
        } catch (_) {}
      }
      return;
    }

    try {
      const currentSet = new Set(existing.apps ? existing.apps.keys() : []);
      const toAdd = targetAppIds.filter((id) => !currentSet.has(id));
      if (!toAdd.length) return;

      if (typeof existing.AsDragDropCollection === 'function') {
        const ddc = existing.AsDragDropCollection();
        if (ddc && typeof ddc.AddApps === 'function') {
          ddc.AddApps(toAdd);
          if (typeof existing.Save === 'function') await existing.Save();
        }
      }
    } catch (_) {}
  }

  async function syncCollections() {
    const cs = window.collectionStore;
    if (!cs || !cs.allAppsCollection || !cs.allAppsCollection.allApps) return;
    const map = await loadVoiceoversMap();
    if (!map.size) return;

    const ownedIds = new Set();
    try {
      for (const app of cs.allAppsCollection.allApps) {
        if (app && app.appid) ownedIds.add(Number(app.appid));
      }
    } catch (_) {}
    if (!ownedIds.size) return;

    const rusIds = [];
    const fanIds = [];

    for (const [appid, entries] of map.entries()) {
      if (!ownedIds.has(appid)) continue;
      const released = entries.filter((e) => e.status === 'released');
      if (!released.length) continue;

      rusIds.push(appid);
      const hasFan = released.some((e) => e.studio_name !== 'Официальная (вне Steam)');
      if (hasFan) fanIds.push(appid);
    }

    await syncCollectionByName('Русская озвучка', rusIds);
    await syncCollectionByName('Фанатская озвучка', fanIds);
  }

  // --- 2. Компактная плашка в шапке игры в Библиотеке Steam (слева от ⚙ ℹ ♥) ---
  function injectLibStyles(doc) {
    if (doc.getElementById('sh-lib-styles')) return;
    const st = doc.createElement('style');
    st.id = 'sh-lib-styles';
    st.textContent = `
      .sh-lib-pill {
        display: inline-flex;
        align-items: center;
        gap: 5px;
        height: 32px;
        padding: 0 11px;
        margin-right: 8px;
        border-radius: 3px;
        font-family: "Motiva Sans", Arial, sans-serif;
        font-size: 12px;
        font-weight: 600;
        cursor: pointer;
        border: 1px solid rgba(255,255,255,0.16);
        transition: filter 0.15s;
        white-space: nowrap;
        text-decoration: none;
      }
      .sh-lib-pill:hover { filter: brightness(1.15); }
      .sh-lib-pill.released {
        background: rgba(76, 135, 34, 0.55);
        border-color: rgba(164, 208, 7, 0.55);
        color: #d2efa9;
      }
      .sh-lib-pill.in_progress {
        background: rgba(165, 118, 28, 0.5);
        border-color: rgba(245, 185, 66, 0.55);
        color: #ffefc7;
      }
    `;
    doc.head.appendChild(st);
  }

  function detectAppIdInLibDoc(doc) {
    const imgs = doc.querySelectorAll('img[src*="/steam/apps/"]');
    for (const img of imgs) {
      const m = (img.getAttribute('src') || '').match(/\/steam\/apps\/(\d+)\/(?:library_hero|logo)/);
      if (m) return parseInt(m[1], 10);
    }
    return null;
  }

  function openExternalUrl(url) {
    if (!url) return;
    try {
      if (window.SteamClient && window.SteamClient.System && window.SteamClient.System.OpenInSystemBrowser) {
        window.SteamClient.System.OpenInSystemBrowser(url);
        return;
      }
    } catch (_) {}
    window.open(url, '_blank');
  }

  function updateLibraryHeaderBadge() {
    if (!window.g_PopupManager || typeof window.g_PopupManager.GetPopups !== 'function') return;
    const popups = window.g_PopupManager.GetPopups();
    for (const popup of popups) {
      const doc = popup && popup.window && popup.window.document;
      if (!doc || !doc.body) continue;

      const appid = detectAppIdInLibDoc(doc);
      const existing = doc.getElementById('sh-lib-voice-pill');

      if (!appid) {
        if (existing) existing.remove();
        continue;
      }

      const entries = voiceoversByApp.get(appid);
      if (!entries || !entries.length) {
        if (existing) existing.remove();
        continue;
      }

      if (existing && existing.dataset.appid === String(appid)) continue;
      if (existing) existing.remove();

      // Ищем правую группу кнопок в шапке игры (⚙, ℹ, ♥)
      const rightControls =
        doc.querySelector('[class*="appdetailsprimarylinkssection_"] [class*="RightControls"]') ||
        doc.querySelector('[class*="AppDetailsHeader"] [class*="RightControls"]') ||
        doc.querySelector('[class*="GameInfoRow"] [class*="RightControls"]') ||
        doc.querySelector('[class*="appactionbar_"] [class*="Right"]') ||
        doc.querySelector('button[aria-label*="Управление"], button[aria-label*="Manage"]')?.parentElement;

      if (!rightControls) continue;

      injectLibStyles(doc);
      const released = entries.filter((e) => e.status === 'released');
      const primary = released[0] || entries[0];
      const isReleased = primary.status === 'released';
      const studios = entries.map((e) => e.studio_name).join(', ');

      const pill = doc.createElement('button');
      pill.id = 'sh-lib-voice-pill';
      pill.type = 'button';
      pill.dataset.appid = String(appid);
      pill.className = `sh-lib-pill ${isReleased ? 'released' : 'in_progress'}`;
      pill.textContent = isReleased ? '🎙 Озвучка' : '🎙 Скоро';
      pill.title = isReleased
        ? `Русская озвучка (${studios}) — нажми, чтобы скачать`
        : `Озвучка в разработке (${studios})`;
      pill.addEventListener('click', (e) => {
        e.stopPropagation();
        if (primary.download_url) openExternalUrl(primary.download_url);
      });

      rightControls.insertBefore(pill, rightControls.firstChild);
    }
  }

  function startMain() {
    loadVoiceoversMap().then(() => {
      let attempts = 0;
      const waitStores = setInterval(() => {
        attempts += 1;
        if (window.collectionStore && window.collectionStore.allAppsCollection) {
          clearInterval(waitStores);
          syncCollections();
          setInterval(syncCollections, 12 * 3600 * 1000);
        } else if (attempts > 30) {
          clearInterval(waitStores);
        }
      }, 1500);

      setInterval(updateLibraryHeaderBadge, 1200);
    });
  }

  if (typeof module !== 'undefined' && module.exports) {
    module.exports = { default: startMain };
  } else {
    startMain();
  }
})();
