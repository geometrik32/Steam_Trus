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
    } catch (e) {
      console.error('[SteamHub] fetch voiceovers error:', e);
    }
    return voiceoversByApp;
  }

  function getOwnedAppIds() {
    const ownedIds = new Set();
    const cs = window.collectionStore;
    if (cs && cs.allAppsCollection) {
      const col = cs.allAppsCollection;
      const sources = [col.allApps, col.apps, col.m_rgApps];
      for (const src of sources) {
        if (!src) continue;
        try {
          if (typeof src.keys === 'function' && src instanceof Map) {
            for (const k of src.keys()) if (Number(k) > 0) ownedIds.add(Number(k));
          } else if (typeof src.values === 'function') {
            for (const v of src.values()) {
              const id = Number(v && (v.appid || v.m_appId || v));
              if (id > 0) ownedIds.add(id);
            }
          } else if (Array.isArray(src)) {
            for (const v of src) {
              const id = Number(v && (v.appid || v.m_appId || v));
              if (id > 0) ownedIds.add(id);
            }
          }
        } catch (_) {}
      }
    }
    if (!ownedIds.size && window.appStore && window.appStore.m_mapApps) {
      try {
        for (const [k, app] of window.appStore.m_mapApps.entries()) {
          if (app && typeof app.BIsOwned === 'function' ? app.BIsOwned() : true) {
            if (Number(k) > 0) ownedIds.add(Number(k));
          }
        }
      } catch (_) {}
    }
    return ownedIds;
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

      const toAdd = targetAppIds.filter((id) => !currentSet.has(id));
      console.error(`[SteamHub] collection "${collectionName}": current=${currentSet.size}, target=${targetAppIds.length}, toAdd=${toAdd.length}`);
      if (!toAdd.length) return;

      if (typeof col.AsDragDropCollection === 'function') {
        const ddc = col.AsDragDropCollection();
        if (ddc && typeof ddc.AddApps === 'function') {
          ddc.AddApps(toAdd);
        } else {
          console.error('[SteamHub] AddApps missing on ddc');
        }
      } else if (typeof cs.AddAppsToCollection === 'function') {
        cs.AddAppsToCollection(col.id, toAdd);
      }

      if (typeof col.Save === 'function') {
        await col.Save();
        console.error(`[SteamHub] saved "${collectionName}"`);
      }
    } catch (e) {
      console.error('[SteamHub] Collection sync error:', collectionName, e);
    }
  }

  let collectionsSyncedOnce = false;
  async function syncCollections() {
    const ownedIds = getOwnedAppIds();
    const map = await loadVoiceoversMap();
    console.error(`[SteamHub] syncCollections check: owned=${ownedIds.size}, voiceovers=${map.size}`);
    if (!ownedIds.size || !map.size) return false;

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
    collectionsSyncedOnce = true;
    return true;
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
    try {
      const href = doc.location ? doc.location.href : '';
      const hm = href.match(/\/library\/app\/(\d+)/);
      if (hm) return parseInt(hm[1], 10);
    } catch (_) {}

    const imgs = doc.querySelectorAll('img[src*="/apps/"]');
    for (const img of imgs) {
      const m = (img.getAttribute('src') || '').match(/\/apps\/(\d+)\/(?:library_hero|logo|header)/);
      if (m) return parseInt(m[1], 10);
    }
    const bgEls = doc.querySelectorAll('[style*="/apps/"]');
    for (const el of bgEls) {
      const m = (el.getAttribute('style') || '').match(/\/apps\/(\d+)\//);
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
    const playBar = doc.querySelector('[class*="appdetailsplaysection_"], [class*="AppDetailsPlaySection"]');
    const scope = playBar || doc.body;
    const winW = doc.defaultView ? doc.defaultView.innerWidth : 1200;

    const candidates = Array.from(scope.querySelectorAll('button, [role="button"], div')).filter((el) => {
      if (el.id === 'sh-lib-voice-pill') return false;
      if (!el.querySelector('svg')) return false;
      const r = el.getBoundingClientRect();
      return r.width >= 22 && r.width <= 54 && r.height >= 22 && r.height <= 48 && r.left > winW * 0.65 && r.top > 80 && r.top < 700;
    });

    if (!candidates.length) return null;
    candidates.sort((a, b) => a.getBoundingClientRect().left - b.getBoundingClientRect().left);
    return candidates[0];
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
      const appid = detectAppIdInLibDoc(doc);
      const existing = doc.getElementById('sh-lib-voice-pill');

      if (!appid) {
        if (existing) existing.remove();
        continue;
      }

      const entries = voiceoversByApp.get(appid);
      if (lastLoggedAppId !== appid) {
        lastLoggedAppId = appid;
        console.error(`[SteamHub] lib appid=${appid}, hasVoice=${Boolean(entries && entries.length)}, docs=${docs.length}`);
      }
      if (!entries || !entries.length) {
        if (existing) existing.remove();
        continue;
      }

      if (existing && existing.dataset.appid === String(appid)) continue;
      if (existing) existing.remove();

      const anchor = findHeaderRightAnchor(doc);
      if (!anchor || !anchor.parentElement) {
        console.error('[SteamHub] header anchor not found for appid=', appid);
        continue;
      }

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
      console.error('[SteamHub] inserted pill for appid=', appid);
    }
  }

  function startMain() {
    console.error('[SteamHub] startMain v2');
    loadVoiceoversMap().then(() => {
      let attempts = 0;
      const waitStores = setInterval(async () => {
        attempts += 1;
        const ok = await syncCollections();
        if (ok) {
          clearInterval(waitStores);
          setInterval(syncCollections, 12 * 3600 * 1000);
        } else if (attempts > 40) {
          clearInterval(waitStores);
          console.error('[SteamHub] owned apps timeout');
        }
      }, 2000);

      setInterval(updateLibraryHeaderBadge, 1200);
    });
  }

  startMain();
  if (typeof module !== 'undefined' && module.exports) {
    module.exports = { default: () => ({ title: 'Steam Hub' }) };
  }
})();
