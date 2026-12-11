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
        const appid = Number(item && item.steam_appid);
        if (!appid || appid <= 0) continue;
        if (!map.has(appid)) map.set(appid, []);
        map.get(appid).push(item);
      }
      voiceoversByApp = map;
      lastFetchTs = Date.now();
    } catch (e) {
      console.error('[SteamHub] fetch voiceovers error:', e);
    }
    return voiceoversByApp;
  }

  function getOwnedAppsMap() {
    const ownedMap = new Map();
    const cs = window.collectionStore;
    if (cs && cs.allAppsCollection) {
      const col = cs.allAppsCollection;
      const sources = [col.allApps, col.apps, col.m_rgApps];
      for (const src of sources) {
        if (!src) continue;
        try {
          if (typeof src.entries === 'function' && src instanceof Map) {
            for (const [k, v] of src.entries()) {
              const id = Number(k);
              if (id > 0 && !ownedMap.has(id)) {
                ownedMap.set(id, v && typeof v === 'object' ? v : { appid: id });
              }
            }
          } else if (typeof src.values === 'function') {
            for (const v of src.values()) {
              const id = Number(v && (v.appid || v.m_appId || v));
              if (id > 0 && !ownedMap.has(id)) {
                ownedMap.set(id, v && typeof v === 'object' ? v : { appid: id });
              }
            }
          } else if (Array.isArray(src)) {
            for (const v of src) {
              const id = Number(v && (v.appid || v.m_appId || v));
              if (id > 0 && !ownedMap.has(id)) {
                ownedMap.set(id, v && typeof v === 'object' ? v : { appid: id });
              }
            }
          }
        } catch (_) {}
      }
    }
    if (!ownedMap.size && window.appStore && window.appStore.m_mapApps) {
      try {
        for (const [k, app] of window.appStore.m_mapApps.entries()) {
          if (app && typeof app.BIsOwned === 'function' ? app.BIsOwned() : true) {
            const id = Number(k);
            if (id > 0) ownedMap.set(id, app);
          }
        }
      } catch (_) {}
    }
    return ownedMap;
  }

  function resolveAppOverview(appid, ownedMap) {
    try {
      if (window.appStore && typeof window.appStore.GetAppOverviewByAppID === 'function') {
        const ov = window.appStore.GetAppOverviewByAppID(appid);
        if (ov) return ov;
      }
    } catch (_) {}
    const fromOwned = ownedMap && ownedMap.get(appid);
    if (fromOwned && typeof fromOwned === 'object' && fromOwned.appid) return fromOwned;
    return { appid };
  }

  // --- 1. Автообновление двух коллекций: «Русская озвучка» и «Фанатская озвучка» ---
  async function syncCollectionByName(collectionName, targetAppIds, ownedMap) {
    const cs = window.collectionStore;
    if (!cs || !cs.userCollections || !targetAppIds.length) return;

    const lower = collectionName.toLowerCase();
    let col = cs.userCollections.find((c) => {
      if (!c) return false;
      const name = (c.displayName || c.strName || '').toLowerCase();
      return name === lower;
    });

    try {
      if (!col && typeof cs.NewUnsavedCollection === 'function') {
        col = cs.NewUnsavedCollection(collectionName, undefined, []);
      }
      if (!col) {
        console.error('[SteamHub] collection not found/created:', collectionName);
        return;
      }

      const currentSet = new Set();
      if (col.apps && typeof col.apps.keys === 'function') {
        for (const k of col.apps.keys()) currentSet.add(Number(k));
      } else if (Array.isArray(col.m_rgApps)) {
        for (const k of col.m_rgApps) currentSet.add(Number(k));
      }

      const toAddIds = targetAppIds.filter((id) => !currentSet.has(id));
      console.error(`[SteamHub] collection "${collectionName}": current=${currentSet.size}, target=${targetAppIds.length}, toAdd=${toAddIds.length}`);
      if (!toAddIds.length) return;

      // В Steam sp.js метод DragDropCollection.AddApps(Z) читает Q.appid у каждого элемента Z!
      const toAddOverviews = toAddIds.map((id) => resolveAppOverview(id, ownedMap));

      if (typeof col.AsDragDropCollection === 'function') {
        const ddc = col.AsDragDropCollection();
        if (ddc && typeof ddc.AddApps === 'function') {
          ddc.AddApps(toAddOverviews);
        } else {
          console.error('[SteamHub] AddApps missing on ddc');
        }
      } else if (typeof cs.AddOrRemoveApp === 'function' && col.id) {
        cs.AddOrRemoveApp(toAddIds, true, col.id);
      }

      if (typeof col.Save === 'function') {
        await col.Save();
      }
      const afterSize = col.apps && typeof col.apps.size === 'number' ? col.apps.size : -1;
      console.error(`[SteamHub] saved "${collectionName}": afterSize=${afterSize}`);
    } catch (e) {
      console.error('[SteamHub] Collection sync error:', collectionName, e);
    }
  }

  async function syncCollections() {
    const ownedMap = getOwnedAppsMap();
    const map = await loadVoiceoversMap();
    console.error(`[SteamHub] syncCollections check: owned=${ownedMap.size}, voiceovers=${map.size}`);
    if (!ownedMap.size || !map.size) return false;

    const rusIds = [];
    const fanIds = [];

    for (const [appid, entries] of map.entries()) {
      if (!ownedMap.has(appid)) continue;
      const released = entries.filter((e) => e.status === 'released');
      if (!released.length) continue;

      rusIds.push(appid);
      const hasFan = released.some((e) => e.studio_name !== 'Официальная (вне Steam)');
      if (hasFan) fanIds.push(appid);
    }

    await syncCollectionByName('Русская озвучка', rusIds, ownedMap);
    await syncCollectionByName('Фанатская озвучка', fanIds, ownedMap);
    return true;
  }

  // --- 2. Компактная плашка в шапке игры в Библиотеке Steam (слева от ⚙ 🎮 ℹ ♥) ---
  function injectLibStyles(doc) {
    if (doc.getElementById('sh-lib-styles')) return;
    const st = doc.createElement('style');
    st.id = 'sh-lib-styles';
    st.textContent = `
      .sh-lib-pill {
        display: inline-flex;
        align-items: center;
        justify-content: center;
        gap: 6px;
        height: 32px;
        padding: 0 12px;
        margin-right: 8px;
        border-radius: 2px;
        font-family: "Motiva Sans", Arial, sans-serif;
        font-size: 12px;
        font-weight: 600;
        letter-spacing: 0.02em;
        cursor: pointer;
        border: 1px solid rgba(255,255,255,0.16);
        transition: filter 0.15s ease, background 0.15s ease;
        white-space: nowrap;
        flex-shrink: 0;
        box-sizing: border-box;
        align-self: center;
      }
      .sh-lib-pill:hover { filter: brightness(1.18); }
      .sh-lib-pill.released {
        background: rgba(76, 135, 34, 0.58);
        border-color: rgba(164, 208, 7, 0.58);
        color: #d2efa9;
      }
      .sh-lib-pill.in_progress {
        background: rgba(165, 118, 28, 0.52);
        border-color: rgba(245, 185, 66, 0.58);
        color: #ffefc7;
      }
    `;
    doc.head.appendChild(st);
  }

  function getCurrentLibraryAppIdFromRouter() {
    try {
      const bm = window.MainWindowBrowserManager;
      const paths = [
        bm && bm.m_lastLocation && bm.m_lastLocation.pathname,
        bm && bm.m_history && bm.m_history.location && bm.m_history.location.pathname,
      ];
      for (const p of paths) {
        if (typeof p === 'string') {
          const m = p.match(/\/library\/app\/(\d+)/i);
          if (m) return parseInt(m[1], 10);
        }
      }
    } catch (_) {}
    return null;
  }

  function detectAppIdInLibDoc(doc) {
    const routerId = getCurrentLibraryAppIdFromRouter();
    if (routerId) return routerId;

    try {
      const href = doc.location ? doc.location.href : '';
      const hm = href.match(/\/library\/app\/(\d+)/i);
      if (hm) return parseInt(hm[1], 10);
    } catch (_) {}

    const imgs = doc.querySelectorAll('img[src]');
    for (const img of imgs) {
      const src = img.getAttribute('src') || '';
      const m =
        src.match(/\/assets\/(\d+)_(?:library_hero|logo|header)/i) ||
        src.match(/librarycache\/(\d+)(?:\/|_)/i) ||
        src.match(/\/apps\/(\d+)\/(?:library_hero|logo|header)/i);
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

  function pickPrimaryVoiceover(entries) {
    const released = entries.filter((e) => e.status === 'released');
    const pool = released.length ? released : entries;
    const directSite = pool.find(
      (e) => e.download_url && !e.download_url.includes('t.me/') && !e.download_url.includes('stopgame.ru')
    );
    return directSite || pool[0];
  }

  function findMenuButtonContainers(doc) {
    // Точный хеш MenuButtonContainer из steamui/sp.js (обёртка кнопки ⚙ внутри AppButtonsContainer)
    const byHash = Array.from(doc.querySelectorAll('._3oddBTkj_FjknCgBnPqcmQ'));
    if (byHash.length) return byHash;

    // Резервный поиск по aria-label кнопки «Управление» / «Manage», на случай обновления хешей Steam
    const byAria = Array.from(doc.querySelectorAll('[aria-label="Управление"], [aria-label="Manage"]'));
    return byAria.map((el) => el.parentElement).filter(Boolean);
  }

  function removeAllPills(doc) {
    const pills = doc.querySelectorAll('.sh-lib-pill');
    for (const p of pills) p.remove();
  }

  let lastLoggedAppId = null;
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
      const anchors = findMenuButtonContainers(doc);
      if (!anchors.length) {
        removeAllPills(doc);
        continue;
      }

      const appid = detectAppIdInLibDoc(doc);
      if (!appid) {
        removeAllPills(doc);
        continue;
      }

      const entries = voiceoversByApp.get(appid);
      if (lastLoggedAppId !== appid) {
        lastLoggedAppId = appid;
        console.error(`[SteamHub] lib appid=${appid}, hasVoice=${Boolean(entries && entries.length)}, anchors=${anchors.length}`);
      }

      if (!entries || !entries.length) {
        removeAllPills(doc);
        continue;
      }

      injectLibStyles(doc);
      const primary = pickPrimaryVoiceover(entries);
      const isReleased = primary.status === 'released';
      const studios = Array.from(new Set(entries.map((e) => e.studio_name).filter(Boolean))).join(', ');

      for (const anchor of anchors) {
        const parent = anchor.parentElement;
        if (!parent) continue;

        const existing = parent.querySelector('.sh-lib-pill');
        if (existing && existing.dataset.appid === String(appid)) continue;
        if (existing) existing.remove();

        const pill = doc.createElement('button');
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

        parent.insertBefore(pill, anchor);
        console.error('[SteamHub] inserted pill for appid=', appid);
      }
    }
  }

  let historyHooked = false;
  function tryHookRouterHistory() {
    if (historyHooked) return;
    try {
      const hist = window.MainWindowBrowserManager && window.MainWindowBrowserManager.m_history;
      if (hist && typeof hist.listen === 'function') {
        historyHooked = true;
        hist.listen(() => {
          setTimeout(updateLibraryHeaderBadge, 120);
          setTimeout(updateLibraryHeaderBadge, 450);
        });
      }
    } catch (_) {}
  }

  function startMain() {
    console.error('[SteamHub] startMain v3');
    loadVoiceoversMap().then(() => {
      let attempts = 0;
      const waitStores = setInterval(async () => {
        attempts += 1;
        tryHookRouterHistory();
        const ok = await syncCollections();
        if (ok) {
          clearInterval(waitStores);
          setInterval(syncCollections, 12 * 3600 * 1000);
        } else if (attempts > 40) {
          clearInterval(waitStores);
          console.error('[SteamHub] owned apps timeout');
        }
      }, 2000);

      setInterval(() => {
        tryHookRouterHistory();
        updateLibraryHeaderBadge();
      }, 700);
    });
  }

  startMain();
  if (typeof module !== 'undefined' && module.exports) {
    module.exports = { default: () => ({ title: 'Steam Hub' }) };
  }
})();
