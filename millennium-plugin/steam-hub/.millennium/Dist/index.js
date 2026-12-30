(function () {
  'use strict';

  const SERVER_URL = 'https://steam.aat-terra.ru';
  let voiceoversByApp = new Map();
  let lastFetchTs = 0;
  let hltbByApp = new Map();
  let lastHltbFetchTs = 0;
  let hltbRefreshTimer = null;
  let singleHltbRequestedAt = new Map();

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

  async function loadLibraryHltb(ownedIds, force = false) {
    if (!ownedIds || !ownedIds.length) return hltbByApp;
    if (!force && hltbByApp.size > 0 && Date.now() - lastHltbFetchTs < 6 * 3600 * 1000) {
      return hltbByApp;
    }
    try {
      const res = await fetch(`${SERVER_URL}/api/library/hltb`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ appids: ownedIds }),
      });
      if (!res.ok) return hltbByApp;
      const data = await res.json();
      const map = new Map();
      const items = (data && data.items) || {};
      for (const [k, v] of Object.entries(items)) {
        const id = Number(k);
        if (id > 0 && v && v.found) {
          map.set(id, v);
        }
      }
      hltbByApp = map;
      lastHltbFetchTs = Date.now();
      const pending = Number(data && data.pending_count) || 0;
      if (pending > 0 && !hltbRefreshTimer) {
        hltbRefreshTimer = setTimeout(() => {
          hltbRefreshTimer = null;
          const currentOwned = Array.from(getOwnedAppsMap().keys());
          if (currentOwned.length) loadLibraryHltb(currentOwned, true);
        }, 15 * 60 * 1000);
      }
    } catch (e) {
      console.error('[SteamHub] fetch library hltb error:', e);
    }
    return hltbByApp;
  }

  function fetchSingleHltbFromCache(appid) {
    const last = singleHltbRequestedAt.get(appid) || 0;
    if (Date.now() - last < 30 * 1000) return;
    singleHltbRequestedAt.set(appid, Date.now());
    fetch(`${SERVER_URL}/api/hltb/${appid}`)
      .then((res) => (res.ok ? res.json() : null))
      .then((data) => {
        if (data && data.found) {
          hltbByApp.set(appid, data);
          updateLibraryHeaderBadge();
        }
      })
      .catch(() => {});
  }

  function formatHoursNumber(val) {
    if (val == null || !Number.isFinite(Number(val)) || Number(val) <= 0) return '';
    const num = Number(val);
    if (num >= 10) return String(Math.round(num));
    const rounded = Math.round(num * 10) / 10;
    return String(rounded).replace('.', ',');
  }

  function formatHours(val) {
    const s = formatHoursNumber(val);
    return s ? `${s} ч.` : '';
  }

  function formatHltbCompact(info) {
    const main = formatHoursNumber(info.main_story);
    const extras = formatHoursNumber(info.main_extras);
    const comp = formatHoursNumber(info.completionist);
    if (main && extras) return `${main} (${extras}) ч.`;
    if (main) return `${main} ч.`;
    if (extras) return `${extras} ч.`;
    if (comp) return `${comp} ч.`;
    return '';
  }

  function buildHltbTooltip(info) {
    const parts = [];
    if (info.main_story) parts.push(`сюжет ~${formatHours(info.main_story)}`);
    if (info.main_extras) parts.push(`с допконтентом ~${formatHours(info.main_extras)}`);
    if (info.completionist) parts.push(`на 100% ~${formatHours(info.completionist)}`);
    return `HowLongToBeat: ${parts.join(' · ')}`;
  }

  function hourglassSvg() {
    return `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="width:100%;height:100%;display:block;"><path d="M5 22h14"/><path d="M5 2h14"/><path d="M17 22v-4.172a2 2 0 0 0-.586-1.414L12 12l-4.414 4.414A2 2 0 0 0 7 17.828V22"/><path d="M7 2v4.172a2 2 0 0 0 .586 1.414L12 12l4.414-4.414A2 2 0 0 0 17 6.172V2"/></svg>`;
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
    loadLibraryHltb(ownedIds);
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
      .sh-lib-pill.released {
        color: #d2efa9;
        background: linear-gradient(to right, #75b022 5%, #588a1b 95%);
      }
      .sh-lib-pill.released:hover {
        color: #ffffff;
        background: linear-gradient(to right, #8ed629 5%, #6aa621 95%);
      }
      .sh-lib-pill.released .sh-wave-icon {
        color: inherit;
      }
      .sh-lib-pill.in_progress .sh-wave-icon {
        color: #f59e0b;
      }
      .sh-lib-pill.bigpicture {
        margin-right: 12px;
        margin-left: 0;
        padding: 0 14px;
        font-size: 14px;
        border-radius: 3px;
      }
      .sh-hltb-stat {
        cursor: pointer;
        transition: opacity 0.15s ease-out;
      }
      .sh-hltb-stat:hover {
        opacity: 0.9;
      }
      .sh-hltb-stat:hover .sh-hltb-value {
        color: #67c1f5 !important;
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

  function removeAllHltbBadges(doc) {
    const badges = doc.querySelectorAll('.sh-hltb-lib, .sh-hltb-stat');
    for (const b of badges) b.remove();
  }

  function isBigPictureDoc(doc, refEl) {
    try {
      const title = String(doc.title || '');
      if (/GamepadUI|Big Picture/i.test(title)) return true;
      if (doc.defaultView && doc.defaultView.name && /GamepadUI/i.test(doc.defaultView.name)) return true;
      if (doc.body && doc.body.classList && doc.body.classList.contains('BasicUI')) return true;
      if (refEl && typeof refEl.closest === 'function' && refEl.closest('.BasicUI')) return true;
    } catch (_) {}
    return false;
  }

  function findAllPlayTimeElements(doc) {
    const labels = new Set(['ВЫ ИГРАЛИ', 'PLAY TIME', 'ИГРОВОЕ ВРЕМЯ']);
    const results = [];
    const seenBlocks = new Set();

    function pushMatch(match) {
      if (!match || !match.statBlock || seenBlocks.has(match.statBlock)) return;
      seenBlocks.add(match.statBlock);
      results.push(match);
    }

    // 1. Точный поиск по реальным классам Steam (обычный режим и Big Picture — все копии панели)
    const knownPlayBlocks = doc.querySelectorAll('.pcJlQbCSw0s-.lMK7gi3by4c-');
    for (const block of knownPlayBlocks) {
      if (block.closest('.sh-hltb-stat') || !block.parentElement) continue;
      const text = (block.textContent || '').replace(/\u00a0/g, ' ').toUpperCase();
      if (!text.includes('ВЫ ИГРАЛИ') && !text.includes('PLAY TIME') && !text.includes('ИГРОВОЕ ВРЕМЯ')) {
        continue;
      }
      const labelEl = block.querySelector('.uTs6uvkNsJc-') || findLeafByTexts(block, labels);
      const valueEl = block.querySelector('._2a1N51LfkC0-');
      if (labelEl && valueEl) {
        pushMatch({ labelEl, valueEl, statBlock: block, isKnownClass: true });
      }
    }
    if (results.length) return results;

    // 2. Поиск среди всех блоков GameStat (если Steam сменит класс-модификатор lMK7gi3by4c-)
    const allStatBlocks = doc.querySelectorAll('.pcJlQbCSw0s-');
    for (const block of allStatBlocks) {
      if (block.closest('.sh-hltb-stat') || !block.parentElement) continue;
      const labelEl = findLeafByTexts(block, labels);
      if (!labelEl) continue;
      const valueEl = block.querySelector('._2a1N51LfkC0-') || labelEl.nextElementSibling;
      if (valueEl) {
        pushMatch({ labelEl, valueEl, statBlock: block, isKnownClass: true });
      }
    }
    if (results.length) return results;

    // 3. Запасной поиск по тексту на случай будущих обновлений Steam
    const candidates = doc.querySelectorAll('div, span');
    for (const el of candidates) {
      if (el.closest('.sh-hltb-stat')) continue;
      if (el.children.length > 0) continue;
      const text = (el.textContent || '').replace(/\u00a0/g, ' ').replace(/:$/, '').trim().toUpperCase();
      if (!labels.has(text)) continue;

      let valueEl = null;
      let next = el.nextElementSibling;
      while (next) {
        if ((next.textContent || '').trim()) {
          valueEl = next;
          break;
        }
        next = next.nextElementSibling;
      }
      if (!valueEl) continue;

      let cur = el.parentElement;
      for (let depth = 0; depth < 6 && cur && cur !== doc.body; depth += 1) {
        const parent = cur.parentElement;
        if (!parent || parent === doc.body) break;
        const pText = (parent.textContent || '').toUpperCase();
        const hasNeighborStat =
          pText.includes('ПОСЛЕДНИЙ ЗАПУСК') ||
          pText.includes('LAST PLAYED') ||
          pText.includes('ДОСТИЖЕНИЯ') ||
          pText.includes('ACHIEVEMENTS') ||
          pText.includes('ОБЛАЧНЫЕ СОХРАНЕНИЯ') ||
          pText.includes('CLOUD STATUS');
        if (hasNeighborStat) {
          const cText = (cur.textContent || '').toUpperCase();
          const containsOther =
            cText.includes('ПОСЛЕДНИЙ ЗАПУСК') ||
            cText.includes('LAST PLAYED') ||
            cText.includes('ДОСТИЖЕНИЯ') ||
            cText.includes('ACHIEVEMENTS');
          if (!containsOther) {
            pushMatch({ labelEl: el, valueEl, statBlock: cur, isKnownClass: false });
            break;
          }
        }
        cur = parent;
      }
    }
    return results;
  }

  function findLeafByTexts(root, targetUpperSet) {
    const els = root.querySelectorAll('div, span');
    for (const el of els) {
      if (el.children.length > 0) continue;
      const t = (el.textContent || '').replace(/\u00a0/g, ' ').replace(/:$/, '').trim().toUpperCase();
      if (targetUpperSet.has(t)) return el;
    }
    return null;
  }

  function findLeafByText(root, targetUpper) {
    return findLeafByTexts(root, new Set([targetUpper]));
  }

  function updateLibraryHltbBadge(doc, appid) {
    try {
      if (!appid) {
        removeAllHltbBadges(doc);
        return;
      }
      const info = hltbByApp.get(appid);
      if (!info) {
        removeAllHltbBadges(doc);
        fetchSingleHltbFromCache(appid);
        return;
      }
      const compact = formatHltbCompact(info);
      if (!compact) {
        removeAllHltbBadges(doc);
        return;
      }

      const foundList = findAllPlayTimeElements(doc);
      if (!foundList.length) return;

      if (!doc.getElementById('sh-lib-styles')) {
        injectLibStyles(doc);
      }

      const validParents = new Set(foundList.map((f) => f.statBlock.parentElement).filter(Boolean));
      for (const stale of doc.querySelectorAll('.sh-hltb-stat')) {
        if (!validParents.has(stale.parentElement)) stale.remove();
      }

      const win = doc.defaultView || window;

      for (const found of foundList) {
        const { statBlock, labelEl, valueEl, isKnownClass } = found;
        const parent = statBlock.parentElement;
        if (!parent) continue;

        const existing = parent.querySelector('.sh-hltb-stat');
        if (
          existing &&
          existing.dataset.appid === String(appid) &&
          existing.dataset.value === compact
        ) {
          continue;
        }
        if (existing) existing.remove();

        const clone = statBlock.cloneNode(true);
        clone.classList.add('sh-hltb-stat');
        clone.dataset.appid = String(appid);
        clone.dataset.value = compact;
        clone.title = buildHltbTooltip(info);

        let clonedLabel = isKnownClass ? clone.querySelector('.uTs6uvkNsJc-') : null;
        if (!clonedLabel) {
          const origLabelUpper = (labelEl.textContent || '').replace(/\u00a0/g, ' ').replace(/:$/, '').trim().toUpperCase();
          clonedLabel = findLeafByText(clone, origLabelUpper);
        }
        if (clonedLabel) {
          clonedLabel.textContent = 'ПРОДОЛЖИТЕЛЬНОСТЬ ИГРЫ';
        }

        let clonedVal = isKnownClass ? clone.querySelector('._2a1N51LfkC0-') : null;
        if (!clonedVal) {
          const origValText = (valueEl.textContent || '').replace(/\u00a0/g, ' ').trim().toUpperCase();
          clonedVal = findLeafByText(clone, origValText);
        }
        if (clonedVal) {
          clonedVal.textContent = compact;
          clonedVal.classList.add('sh-hltb-value');
        } else {
          const candidates = clone.querySelectorAll('div, span');
          for (const c of candidates) {
            if (c === clonedLabel || c.children.length > 0) continue;
            if ((c.textContent || '').trim()) {
              c.textContent = compact;
              c.classList.add('sh-hltb-value');
              break;
            }
          }
        }

        const origSvg = clone.querySelector('svg');
        if (origSvg && origSvg.parentElement) {
          const wrapper = origSvg.parentElement;
          const srcSvg = statBlock.querySelector('svg');
          const color = srcSvg ? win.getComputedStyle(srcSvg).color : '';
          wrapper.innerHTML = hourglassSvg();
          const newSvg = wrapper.querySelector('svg');
          if (newSvg && color) {
            newSvg.style.color = color;
          }
        }

        clone.addEventListener('click', (e) => {
          e.stopPropagation();
          if (info.hltb_url) openExternalUrl(info.hltb_url);
        });

        parent.insertBefore(clone, statBlock.nextSibling);
      }
    } catch (e) {
      console.error('[SteamHub] hltb render error:', e);
    }
  }

  function findVoiceoverPillTarget(anchor) {
    const parent = anchor.parentElement;
    if (!parent) return null;
    // В Big Picture кнопка управления (🎮) стоит слева от шестерёнки (⚙) — вставляем плашку левее всей группы иконок
    let insertBeforeEl = anchor;
    const isBp = isBigPictureDoc(anchor.ownerDocument, anchor);
    if (isBp) {
      let prev = anchor.previousElementSibling;
      while (prev && !prev.classList.contains('sh-lib-pill')) {
        const rect = prev.getBoundingClientRect();
        if (rect.width > 0 && rect.width <= 80 && rect.height >= 28) {
          insertBeforeEl = prev;
          prev = prev.previousElementSibling;
        } else {
          break;
        }
      }
    }
    return { parent, insertBeforeEl, isBp };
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
      if (!appid) {
        removeAllPills(doc);
        removeAllHltbBadges(doc);
        continue;
      }

      updateLibraryHltbBadge(doc, appid);

      const anchors = findMenuButtonContainers(doc);
      if (!anchors.length) {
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
        const target = findVoiceoverPillTarget(anchor);
        if (!target) continue;
        const { parent, insertBeforeEl, isBp } = target;

        const existing = parent.querySelector('.sh-lib-pill');
        if (
          existing &&
          existing.dataset.appid === String(appid) &&
          existing.nextElementSibling === insertBeforeEl
        ) {
          continue;
        }
        if (existing) existing.remove();

        const pill = doc.createElement('button');
        pill.type = 'button';
        pill.dataset.appid = String(appid);
        pill.className = `sh-lib-pill ${isReleased ? 'released' : 'in_progress'}${isBp ? ' bigpicture' : ''}`;
        pill.innerHTML = `<span class="sh-wave-icon">${voiceWaveSvg(isBp ? 17 : 15)}</span><span>${isReleased ? 'Озвучка' : 'Скоро'}</span>`;
        if (isBp) {
          const refH = Math.round(insertBeforeEl.getBoundingClientRect().height || anchor.getBoundingClientRect().height);
          if (refH >= 32 && refH <= 56) {
            pill.style.height = `${refH}px`;
          }
        }
        pill.addEventListener('click', (e) => {
          e.stopPropagation();
          if (primary.download_url) openExternalUrl(primary.download_url);
        });

        parent.insertBefore(pill, insertBeforeEl);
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
