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

    let col = cs.userCollections.find(
      (c) => c && c.strName && c.strName.toLowerCase() === collectionName.toLowerCase()
    );

    try {
      if (!col && typeof cs.NewUnsavedCollection === 'function') {
        col = cs.NewUnsavedCollection(collectionName, undefined, []);
      }
      if (!col) return;

      const currentSet = new Set();
      if (col.apps && typeof col.apps.keys === 'function') {
        for (const k of col.apps.keys()) currentSet.add(Number(k));
      } else if (Array.isArray(col.m_rgApps)) {
        for (const k of col.m_rgApps) currentSet.add(Number(k));
      }

      const toAdd = targetAppIds.filter((id) => !currentSet.has(id));
      if (!toAdd.length) return;

      if (typeof col.AsDragDropCollection === 'function') {
        const ddc = col.AsDragDropCollection();
        if (ddc && typeof ddc.AddApps === 'function') {
          ddc.AddApps(toAdd);
        }
      } else if (typeof cs.AddAppsToCollection === 'function') {
        cs.AddAppsToCollection(col.id, toAdd);
      }

      if (typeof col.Save === 'function') {
        await col.Save();
      }
    } catch (e) {
      console.warn('[SteamHub] Collection sync error:', collectionName, e);
    }
  }

  async function syncCollections() {
    const cs = window.collectionStore;
    if (!cs || !cs.allAppsCollection) return;
    const allApps = cs.allAppsCollection.allApps || cs.allAppsCollection.apps;
    if (!allApps) return;

    const map = await loadVoiceoversMap();
    if (!map.size) return;

    const ownedIds = new Set();
    try {
      const iter = typeof allApps.values === 'function' ? allApps.values() : allApps;
      for (const app of iter) {
        const id = Number(app && (app.appid || app.m_appId || app));
        if (id > 0) ownedIds.add(id);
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
        height: 30px;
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
        flex-shrink: 0;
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

  function findHeaderRightAnchor(doc) {
    // 1. Ищем панель с кнопкой «Играть» / PlaySection
    const playBar = doc.querySelector('[class*="appdetailsplaysection_"], [class*="AppDetailsPlaySection"]');
    const scope = playBar || doc.body;
    const winW = doc.defaultView ? doc.defaultView.innerWidth : 1200;

    // 2. Ищем кнопки в правой части шапки (⚙, 🎮, ℹ, ♥) по координатам и SVG
    const candidates = Array.from(scope.querySelectorAll('button, [role="button"]')).filter((el) => {
      if (el.id === 'sh-lib-voice-pill') return false;
      const r = el.getBoundingClientRect();
      return r.width >= 20 && r.width <= 60 && r.height >= 20 && r.height <= 60 && r.left > winW * 0.6 && r.top > 120 && r.top < 600;
    });

    if (!candidates.length) return null;
    candidates.sort((a, b) => a.getBoundingClientRect().left - b.getBoundingClientRect().left);
    return candidates[0];
  }

  function updateLibraryHeaderBadge() {
    const docs = [];
    if (window.g_PopupManager && typeof window.g_PopupManager.GetPopups === 'function') {
      for (const p of window.g_PopupManager.GetPopups()) {
        if (p && p.window && p.window.document && p.window.document.body) {
          docs.push(p.window.document);
        }
      }
    }
    if (!docs.length && document && document.body) docs.push(document);

    for (const doc of docs) {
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

      const anchor = findHeaderRightAnchor(doc);
      if (!anchor || !anchor.parentElement) continue;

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

      anchor.parentElement.insertBefore(pill, anchor);
    }
  }

  function startMain() {
    console.error('[SteamHub] startMain called');
    loadVoiceoversMap().then((m) => {
      console.error('[SteamHub] voiceovers loaded:', m.size);
      let attempts = 0;
      const waitStores = setInterval(() => {
        attempts += 1;
        if (window.collectionStore && window.collectionStore.allAppsCollection) {
          clearInterval(waitStores);
          console.error('[SteamHub] stores ready, syncing collections');
          syncCollections();
          setInterval(syncCollections, 12 * 3600 * 1000);
        } else if (attempts > 30) {
          clearInterval(waitStores);
          console.error('[SteamHub] stores timeout');
        }
      }, 1500);

      setInterval(updateLibraryHeaderBadge, 1200);
    });
  }

  startMain();
  if (typeof module !== 'undefined' && module.exports) {
    module.exports = { default: () => ({ title: 'Steam Hub' }) };
  }
})();
