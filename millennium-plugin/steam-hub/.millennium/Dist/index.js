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

  async function fetchOfficialRussianAudioIds(ownedIds) {
    try {
      const res = await fetch(`${SERVER_URL}/api/library/voiceovers`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ appids: ownedIds }),
      });
      if (!res.ok) return [];
      const data = await res.json();
      return Array.isArray(data.official_audio_appids) ? data.official_audio_appids.map(Number).filter((x) => x > 0) : [];
    } catch (e) {
      console.error('[SteamHub] fetch official ru audio error:', e);
      return [];
    }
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
      if (!col) return;

      const currentSet = new Set();
      if (col.apps && typeof col.apps.keys === 'function') {
        for (const k of col.apps.keys()) currentSet.add(Number(k));
      } else if (Array.isArray(col.m_rgApps)) {
        for (const k of col.m_rgApps) currentSet.add(Number(k));
      }

      const toAddIds = targetAppIds.filter((id) => !currentSet.has(id));
      if (!toAddIds.length) return;

      const toAddOverviews = toAddIds.map((id) => resolveAppOverview(id, ownedMap));

      if (typeof col.AsDragDropCollection === 'function') {
        const ddc = col.AsDragDropCollection();
        if (ddc && typeof ddc.AddApps === 'function') {
          ddc.AddApps(toAddOverviews);
        }
      } else if (typeof cs.AddOrRemoveApp === 'function' && col.id) {
        cs.AddOrRemoveApp(toAddIds, true, col.id);
      }

      if (typeof col.Save === 'function') {
        await col.Save();
      }
      const afterSize = col.apps && typeof col.apps.size === 'number' ? col.apps.size : -1;
      console.error(`[SteamHub] synced "${collectionName}": added=${toAddIds.length}, total=${afterSize}`);
    } catch (e) {
      console.error('[SteamHub] Collection sync error:', collectionName, e);
    }
  }

  async function syncCollections() {
    const ownedMap = getOwnedAppsMap();
    const map = await loadVoiceoversMap();
    if (!ownedMap.size || !map.size) return false;

    const ownedIds = Array.from(ownedMap.keys());
    const officialRuIds = await fetchOfficialRussianAudioIds(ownedIds);

    const rusSet = new Set(officialRuIds.filter((id) => ownedMap.has(id)));
    const fanSet = new Set();

    for (const [appid, entries] of map.entries()) {
      if (!ownedMap.has(appid)) continue;
      const released = entries.filter((e) => e.status === 'released');
      if (!released.length) continue;

      rusSet.add(appid);
      const hasFan = released.some((e) => e.studio_name !== 'Официальная (вне Steam)');
      if (hasFan) fanSet.add(appid);
    }

    await syncCollectionByName('Русская озвучка', Array.from(rusSet), ownedMap);
    await syncCollectionByName('Фанатская озвучка', Array.from(fanSet), ownedMap);
    return true;
  }

  // --- 2. Кнопка озвучки в шапке игры в точном стиле Steam (слева от ⚙ 🎮 ℹ ♥) ---
  function voiceWaveSvg(size) {
    return `<svg width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" style="display:block;flex-shrink:0;"><line x1="4" y1="9" x2="4" y2="15"/><line x1="9.3" y1="5" x2="9.3" y2="19"/><line x1="14.6" y1="3" x2="14.6" y2="21"/><line x1="20" y1="8" x2="20" y2="16"/></svg>`;
  }

  function injectLibStyles(doc) {
    const existing = doc.getElementById('sh-lib-styles');
    if (existing) existing.remove();
    const st = doc.createElement('style');
    st.id = 'sh-lib-styles';
    st.textContent = `
      .sh-lib-pill {
        display: inline-flex;
        align-items: center;
        justify-content: center;
        gap: 6px;
        height: 32px;
        padding: 0 11px;
        margin-right: 8px;
        border-radius: 3px;
        font-family: "Motiva Sans", Arial, sans-serif;
        font-size: 12px;
        font-weight: 500;
        letter-spacing: 0.01em;
        cursor: pointer;
        border: none;
        background: rgba(255, 255, 255, 0.1);
        color: rgba(255, 255, 255, 0.78);
        transition: background 0.15s ease-out, color 0.15s ease-out;
        white-space: nowrap;
        flex-shrink: 0;
        box-sizing: border-box;
        align-self: center;
      }
      .sh-lib-pill:hover {
        background: rgba(255, 255, 255, 0.18);
        color: #ffffff;
      }
      .sh-lib-pill .sh-wave-icon {
        display: inline-flex;
        align-items: center;
      }
      .sh-lib-pill.released .sh-wave-icon {
        color: #a4d007;
      }
      .sh-lib-pill.in_progress .sh-wave-icon {
        color: #f59e0b;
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
    const byHash = Array.from(doc.querySelectorAll('._3oddBTkj_FjknCgBnPqcmQ'));
    if (byHash.length) return byHash;

    const byAria = Array.from(doc.querySelectorAll('[aria-label="Управление"], [aria-label="Manage"]'));
    return byAria.map((el) => el.parentElement).filter(Boolean);
  }

  function removeAllPills(doc) {
    const pills = doc.querySelectorAll('.sh-lib-pill');
    for (const p of pills) p.remove();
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
      if (!entries || !entries.length) {
        removeAllPills(doc);
        continue;
      }

      if (!doc.getElementById('sh-lib-styles')) {
        injectLibStyles(doc);
      }

      const primary = pickPrimaryVoiceover(entries);
      const isReleased = primary.status === 'released';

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
        pill.innerHTML = `<span class="sh-wave-icon">${voiceWaveSvg(15)}</span><span>${isReleased ? 'Озвучка' : 'Скоро'}</span>`;
        pill.addEventListener('click', (e) => {
          e.stopPropagation();
          if (primary.download_url) openExternalUrl(primary.download_url);
        });

        parent.insertBefore(pill, anchor);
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
