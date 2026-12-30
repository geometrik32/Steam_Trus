(function () {
  'use strict';

  if (window.__steamHubLoaded) return;
  window.__steamHubLoaded = true;

  const DEFAULT_SERVER_URL = 'https://steam.aat-terra.ru';
  const STORAGE_SERVER_KEY = 'steam_hub_server_url';
  const STORAGE_RATE_KEY = 'steam_hub_rate_cache';
  const RATE_CACHE_TTL_MS = 60 * 60 * 1000; // 1 час

  function getServerUrl() {
    return (localStorage.getItem(STORAGE_SERVER_KEY) || DEFAULT_SERVER_URL).replace(/\/+$/, '');
  }

  function injectStyles() {
    if (document.getElementById('steam-hub-styles')) return;
    const style = document.createElement('style');
    style.id = 'steam-hub-styles';
    style.textContent = `
      /* Фирменный тултип Steam */
      #sh-steam-tooltip {
        position: fixed;
        z-index: 999999;
        pointer-events: none;
        display: none;
        background: #c2c2c2;
        color: #1b2838;
        font-family: "Motiva Sans", Arial, sans-serif;
        font-size: 11px;
        font-weight: 600;
        padding: 4px 8px;
        border-radius: 3px;
        box-shadow: 0 2px 8px rgba(0, 0, 0, 0.55);
        white-space: nowrap;
      }

      /* Блок озвучки и цен в точном стиле .game_area_purchase_game */
      .sh-steam-box {
        background: linear-gradient(-60deg, rgba(226, 244, 255, 0.3) 5%, rgba(84, 107, 115, 0.3) 95%);
        border: none;
        border-radius: 4px;
        padding: 16px;
        margin: 0 0 16px 0;
        color: #c6d4df;
        font-family: "Motiva Sans", Sans-serif;
        font-size: 13px;
        position: relative;
      }
      .sh-steam-box.vo-released {
        background: linear-gradient(-60deg, rgba(164, 208, 7, 0.22) 5%, rgba(45, 75, 40, 0.45) 95%);
      }
      .sh-steam-box.vo-progress {
        background: linear-gradient(-60deg, rgba(245, 158, 11, 0.24) 5%, rgba(85, 55, 25, 0.48) 95%);
      }
      .sh-flex-between {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        justify-content: space-between;
        gap: 10px;
      }
      .sh-title {
        font-size: 21px;
        font-weight: normal;
        color: #ffffff;
        font-family: "Motiva Sans", Sans-serif;
        line-height: 1.25;
      }
      .sh-sub {
        color: #c6d4df;
        font-size: 12px;
        margin-top: 2px;
      }

      /* Кнопки в стиле Steam */
      .sh-steam-btn {
        display: inline-block;
        padding: 0 14px;
        height: 30px;
        line-height: 30px;
        border-radius: 2px;
        font-family: "Motiva Sans", Arial, sans-serif;
        font-size: 13px;
        font-weight: 500;
        text-decoration: none !important;
        cursor: pointer;
        border: none;
        color: #67c1f5 !important;
        background: rgba(103, 193, 245, 0.18);
        transition: background 0.15s, color 0.15s;
      }
      .sh-steam-btn:hover {
        background: linear-gradient(-60deg, #417a9b 5%, #67c1f5 95%);
        color: #ffffff !important;
      }
      .sh-steam-btn.primary {
        padding: 0 15px;
        color: #ffffff !important;
        background: linear-gradient(90deg, #06bfff 0%, #2d73ff 100%);
        transition: filter 0.15s ease, opacity 0.15s ease;
      }
      .sh-steam-btn.primary:hover {
        background: linear-gradient(90deg, #06bfff 0%, #2d73ff 100%);
        filter: brightness(1.12);
        color: #ffffff !important;
      }
      .sh-steam-btn.green {
        color: #d2efa9 !important;
        background: linear-gradient(to right, #75b022 5%, #588a1b 95%);
      }
      .sh-steam-btn.green:hover {
        color: #ffffff !important;
        background: linear-gradient(to right, #8ed629 5%, #6aa621 95%);
      }
      .sh-steam-btn:disabled {
        opacity: 0.6;
        cursor: wait;
      }

      /* Компактная метка в таблице языков Steam */
      .sh-lang-badge {
        display: inline-flex;
        align-items: center;
        justify-content: center;
        margin: 0;
        vertical-align: middle;
        cursor: default;
      }
      .sh-lang-badge.released {
        color: #a4d007;
      }
      .sh-lang-badge.in_progress {
        color: #f59e0b;
      }

      /* Список предложений площадок */
      .sh-offers {
        margin-top: 12px;
        background: rgba(0, 0, 0, 0.22);
        border-radius: 3px;
        padding: 4px 12px;
      }
      .sh-offer-row {
        display: flex;
        justify-content: space-between;
        align-items: center;
        gap: 12px;
        padding: 6px 0;
        border-bottom: 1px solid rgba(255, 255, 255, 0.05);
      }
      .sh-offer-left {
        flex: 1;
        min-width: 0;
        display: flex;
        align-items: center;
        white-space: nowrap;
      }
      .sh-offer-title-wrap {
        flex: 1;
        min-width: 0;
        overflow: hidden;
        white-space: nowrap;
      }
      .sh-offer-title-inner {
        display: inline-block;
        white-space: nowrap;
      }
      @keyframes sh-pingpong {
        0%, 15% { transform: translateX(0); }
        45%, 65% { transform: translateX(var(--sh-scroll, 0px)); }
        95%, 100% { transform: translateX(0); }
      }
      .sh-offer-title-inner.sh-marquee {
        animation: sh-pingpong 7s ease-in-out infinite;
      }
      .sh-offer-row:hover .sh-offer-title-inner.sh-marquee {
        animation-play-state: paused;
      }
      .sh-offer-row:last-child { border-bottom: none; }
      .sh-price-action {
        display: inline-flex;
        align-items: center;
        border-radius: 2px;
        overflow: hidden;
        flex-shrink: 0;
      }
      .sh-offer-price {
        display: inline-block;
        height: 34px;
        line-height: 34px;
        padding: 0 10px;
        text-align: right;
        font-variant-numeric: tabular-nums;
        background: #000000;
        color: #c6d4df;
        font-size: 13px;
        font-weight: 500;
        white-space: nowrap;
        box-sizing: border-box;
      }
      .sh-price-action .sh-steam-btn.green {
        height: 34px;
        line-height: 34px;
        padding: 0 15px;
        border-radius: 0 2px 2px 0;
      }
      .sh-market-brand {
        display: inline-flex;
        align-items: center;
        gap: 5px;
        font-size: 12px;
        font-weight: 700;
        margin-right: 8px;
      }
      .sh-market-brand img {
        width: 15px;
        height: 15px;
        border-radius: 3px;
        object-fit: contain;
        vertical-align: middle;
      }
      .sh-market-brand.ggsel { color: #44cf5e; }
      .sh-market-brand.plati { color: #ffa726; }
      .sh-hltb-row {
        margin-top: 6px;
      }
      .sh-hltb-link,
      .sh-hltb-btn {
        color: #67c1f5 !important;
        background: none;
        border: none;
        padding: 0;
        margin: 0;
        font-family: inherit;
        font-size: inherit;
        cursor: pointer;
        text-decoration: none;
      }
      .sh-hltb-link:hover,
      .sh-hltb-btn:hover {
        color: #ffffff !important;
      }
      .sh-hltb-btn:disabled {
        color: #8f98a0 !important;
        cursor: wait;
      }
      .sh-hltb-muted {
        color: #8f98a0;
      }
    `;
    document.head.appendChild(style);
  }

  // --- Единый тултип в стиле Steam ---
  let tooltipEl = null;
  function setupTooltip() {
    if (document.getElementById('sh-steam-tooltip')) return;
    tooltipEl = document.createElement('div');
    tooltipEl.id = 'sh-steam-tooltip';
    document.body.appendChild(tooltipEl);

    document.addEventListener('mouseover', (e) => {
      const target = e.target && e.target.closest ? e.target.closest('[data-sh-tip]') : null;
      if (!target) return;
      tooltipEl.textContent = target.getAttribute('data-sh-tip');
      tooltipEl.style.display = 'block';
    });

    document.addEventListener('mousemove', (e) => {
      if (!tooltipEl || tooltipEl.style.display === 'none') return;
      tooltipEl.style.left = (e.clientX + 12) + 'px';
      tooltipEl.style.top = (e.clientY + 16) + 'px';
    });

    document.addEventListener('mouseout', (e) => {
      const target = e.target && e.target.closest ? e.target.closest('[data-sh-tip]') : null;
      if (target && tooltipEl) {
        tooltipEl.style.display = 'none';
      }
    });
  }

  // Запросы выполняются через фоновый service worker расширения,
  // чтобы не зависеть от ограничений CSP страницы Steam.
  function fetchJson(path) {
    const url = getServerUrl() + path;
    return new Promise((resolve, reject) => {
      chrome.runtime.sendMessage({ type: 'SH_FETCH_JSON', url }, (response) => {
        if (chrome.runtime.lastError) {
          reject(new Error(chrome.runtime.lastError.message));
          return;
        }
        if (!response || !response.ok) {
          reject(new Error((response && response.error) || 'Request failed'));
          return;
        }
        resolve(response.data);
      });
    });
  }

  async function getRate() {
    try {
      const raw = localStorage.getItem(STORAGE_RATE_KEY);
      if (raw) {
        const cached = JSON.parse(raw);
        if (Date.now() - cached.ts < RATE_CACHE_TTL_MS && cached.effective_rate) {
          return cached;
        }
      }
    } catch (_) {}

    try {
      const data = await fetchJson('/api/rate');
      const cached = { effective_rate: data.effective_rate, markup_percent: data.markup_percent, ts: Date.now() };
      localStorage.setItem(STORAGE_RATE_KEY, JSON.stringify(cached));
      return cached;
    } catch (_) {
      return null;
    }
  }

  // --- 1. Полная замена KZT -> RUB везде в магазине (при наведении только сумма в ₸) ---
  const KZT_REGEX = /(\d[\d\s\u00a0]*(?:[.,]\d+)?)\s*₸/g;
  const SKIP_TAGS = new Set(['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEXTAREA', 'INPUT', 'SELECT']);

  function convertTextNode(textNode, rateInfo) {
    const text = textNode.nodeValue;
    if (!text || !text.includes('₸')) return;
    const parent = textNode.parentElement;
    if (!parent || SKIP_TAGS.has(parent.tagName)) return;
    if (parent.closest('#sh-price-panel, #sh-vo-banner, #sh-steam-tooltip')) return;

    let replaced = false;
    const originals = [];
    const newText = text.replace(KZT_REGEX, (match, numStr) => {
      const kzt = parseFloat(numStr.replace(/[\s\u00a0]/g, '').replace(',', '.'));
      if (!Number.isFinite(kzt) || kzt <= 0) return match;
      replaced = true;
      const formattedKzt = Math.round(kzt).toLocaleString('ru-RU') + ' ₸';
      originals.push(formattedKzt);
      const rub = Math.round(kzt * rateInfo.effective_rate);
      return `${rub.toLocaleString('ru-RU')} ₽`;
    });

    if (replaced) {
      textNode.nodeValue = newText;
      parent.setAttribute('data-sh-tip', originals.join(' / '));
    }
  }

  function convertPricesOnPage(rateInfo, root = document.body) {
    if (!rateInfo || !rateInfo.effective_rate || !root) return;
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, null);
    const toProcess = [];
    let node;
    while ((node = walker.nextNode())) {
      if (node.nodeValue && node.nodeValue.includes('₸')) {
        toProcess.push(node);
      }
    }
    for (const n of toProcess) {
      convertTextNode(n, rateInfo);
    }
  }

  // --- 2. Страница игры: озвучки + таблица языков + кнопка цен ---
  function getAppIdFromUrl() {
    const m = window.location.pathname.match(/^\/app\/(\d+)/);
    return m ? parseInt(m[1], 10) : null;
  }

  function voiceWaveSvg(size) {
    return `<svg width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" style="display:block;flex-shrink:0;"><line x1="4" y1="9" x2="4" y2="15"/><line x1="9.3" y1="5" x2="9.3" y2="19"/><line x1="14.6" y1="3" x2="14.6" y2="21"/><line x1="20" y1="8" x2="20" y2="16"/></svg>`;
  }

  function russianLetterSvg(size) {
    return `<svg width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" style="display:block;flex-shrink:0;"><line x1="17" y1="4" x2="17" y2="20"/><path d="M17 4H11C8.2 4 6.5 5.9 6.5 8.5S8.2 13 11 13H17"/><line x1="12" y1="13" x2="6.5" y2="20"/></svg>`;
  }

  function appendLangBadge(cell, svgHtml, tip, isReleased) {
    if (!cell || cell.querySelector('.sh-lang-badge')) return false;
    const badge = document.createElement('span');
    badge.className = `sh-lang-badge ${isReleased ? 'released' : 'in_progress'}`;
    badge.innerHTML = svgHtml;
    badge.setAttribute('data-sh-tip', tip);
    cell.appendChild(badge);
    return true;
  }

  function renderVoiceoverBanner(voiceovers, purchaseArea) {
    if (!voiceovers.length || document.getElementById('sh-vo-banner')) return;

    const released = voiceovers.filter((v) => v.status === 'released');
    const primary = released[0] || voiceovers[0];
    const isReleased = primary.status === 'released';
    const studios = voiceovers.map((v) => v.studio_name).join(', ');

    const banner = document.createElement('div');
    banner.id = 'sh-vo-banner';
    banner.className = `sh-steam-box ${isReleased ? 'vo-released' : 'vo-progress'}`;
    banner.innerHTML = `
      <div class="sh-flex-between">
        <div>
          <div class="sh-title" style="display:flex;align-items:center;gap:8px;">
            <span style="color:${isReleased ? '#a4d007' : '#f59e0b'};">${voiceWaveSvg(18)}</span>
            <span>${isReleased ? 'Есть живая русская озвучка' : 'Русская озвучка в разработке'}</span>
          </div>
          <div class="sh-sub">Студия: ${studios}</div>
        </div>
        <div>
          ${primary.download_url ? `<a class="sh-steam-btn ${isReleased ? 'green' : ''}" href="${primary.download_url}" target="_blank" rel="noopener noreferrer">${isReleased ? 'Скачать озвучку' : 'Открыть'}</a>` : ''}
        </div>
      </div>
    `;
    const pricePanel = document.getElementById('sh-price-panel');
    purchaseArea.parentNode.insertBefore(banner, pricePanel || purchaseArea);
  }

  function markLanguageTable(voiceovers) {
    if (!voiceovers.length) return;
    const table = document.querySelector('table.game_language_options');
    if (!table || table.dataset.shMarked === '1') return;

    const released = voiceovers.filter((v) => v.status === 'released');
    const isReleased = released.length > 0;
    const studios = (isReleased ? released : voiceovers).map((v) => v.studio_name).join(', ');

    const rows = table.querySelectorAll('tr');
    for (const row of rows) {
      const firstCell = row.querySelector('td.ellipsis');
      if (!firstCell) continue;
      const langText = firstCell.textContent.trim().toLowerCase();
      if (langText === 'русский' || langText === 'russian') {
        let checkCells = row.querySelectorAll('td.checkcol');
        if (checkCells.length < 3) {
          row.classList.remove('unsupported');
          while (firstCell.nextElementSibling) {
            firstCell.nextElementSibling.remove();
          }
          for (let i = 0; i < 3; i += 1) {
            const td = document.createElement('td');
            td.className = 'checkcol';
            row.appendChild(td);
          }
          checkCells = row.querySelectorAll('td.checkcol');
        }

        const textTip = isReleased
          ? `Перевод текста в озвучке: ${studios}`
          : `Перевод текста в разработке: ${studios}`;
        const audioTip = isReleased ? `Живая озвучка: ${studios}` : `В разработке: ${studios}`;

        let marked = false;
        for (const textCell of [checkCells[0], checkCells[2]]) {
          if (textCell && !textCell.textContent.trim()) {
            if (appendLangBadge(textCell, russianLetterSvg(15), textTip, isReleased)) {
              marked = true;
            }
          }
        }
        if (appendLangBadge(checkCells[1], voiceWaveSvg(15), audioTip, isReleased)) {
          marked = true;
        }
        if (marked) {
          table.dataset.shMarked = '1';
        }
        break;
      }
    }
  }

  function renderMarketBadge(market) {
    const isGgsel = market.toLowerCase().includes('ggsel');
    const cls = isGgsel ? 'ggsel' : 'plati';
    const iconUrl = isGgsel
      ? 'https://static.ggsel.com/ggsel/jx8oFw5a-Vv_TPKa3G67m/favicon-ggsel.ico'
      : 'https://plati.market/favicon.ico';
    return `<span class="sh-market-brand ${cls}"><img src="${iconUrl}" alt="" />${market}</span>`;
  }

  function renderPricePanel(appid, purchaseArea) {
    if (document.getElementById('sh-price-panel')) return;
    const panel = document.createElement('div');
    panel.id = 'sh-price-panel';
    panel.className = 'sh-steam-box';
    panel.innerHTML = `
      <div class="sh-flex-between">
        <div>
          <div class="sh-title">Маркетплейсы</div>
          <div class="sh-sub">Ключи и подарки (Plati.Market · GGSEL) и минимум цены Steam</div>
        </div>
        <div style="display:flex; gap:8px; align-items:center;">
          <button class="sh-steam-btn primary" id="sh-check-prices-btn">Проверить</button>
          <a class="sh-steam-btn" href="https://steamdb.info/app/${appid}/" target="_blank" rel="noopener noreferrer">SteamDB</a>
        </div>
      </div>
      <div id="sh-price-result"></div>
    `;
    purchaseArea.parentNode.insertBefore(panel, purchaseArea);

    const btn = document.getElementById('sh-check-prices-btn');
    const resultEl = document.getElementById('sh-price-result');

    btn.addEventListener('click', async () => {
      btn.disabled = true;
      btn.textContent = 'Загрузка…';
      resultEl.innerHTML = '<div class="sh-sub" style="margin-top:8px;">Проверяем минимум KZ, Plati.Market и GGSEL…</div>';

      try {
        const d = await fetchJson(`/api/prices/${appid}`);
        const low = d.historical_low || {};
        const offers = (d.markets && d.markets.offers) || [];
        const marketErrors = (d.markets && d.markets.errors) || [];

        const lowText = low.available
          ? `${low.low_rub != null ? `<strong style="color:#fff;">${low.low_rub.toLocaleString('ru-RU')} ₽</strong> ` : ''}${low.low_kzt != null ? `<span class="sh-sub">(${low.low_kzt.toLocaleString('ru-RU')} ₸)</span>` : ''}${low.cut_percent != null ? ` · макс. скидка <strong style="color:#a4d007;">-${low.cut_percent}%</strong>` : ''}`
          : `<span class="sh-sub">${low.note || 'Нет данных'}</span>`;

        const errorsHtml = marketErrors.length
          ? `<div class="sh-sub" style="margin-top:6px;color:#e5c07b;">Не удалось опросить: ${marketErrors.join('; ')}</div>`
          : '';

        const offersHtml = offers.length
          ? offers.map((o) => `
              <div class="sh-offer-row">
                <div class="sh-offer-left" data-sh-tip="${o.title.replace(/"/g, '&quot;')}">
                  ${renderMarketBadge(o.market)}
                  <span class="sh-sub" style="margin-right:6px;">${o.kind}</span>
                  <div class="sh-offer-title-wrap"><span class="sh-offer-title-inner">${o.title}</span></div>
                </div>
                <div class="sh-price-action">
                  <span class="sh-offer-price">${o.price_rub.toLocaleString('ru-RU')} ₽</span>
                  <a class="sh-steam-btn green" href="${o.url}" target="_blank" rel="noopener noreferrer">Открыть</a>
                </div>
              </div>
            `).join('')
          : '<div class="sh-sub" style="margin-top:6px;">Подходящих ключей и гифтов не найдено.</div>';

        resultEl.innerHTML = `
          <div style="margin-top:10px;">
            Исторический минимум SteamDB (KZ): ${lowText}
          </div>
          <div class="sh-offers">${offersHtml}${errorsHtml}</div>
        `;

        const priceEls = Array.from(resultEl.querySelectorAll('.sh-offer-price'));
        if (priceEls.length) {
          const maxPriceWidth = Math.ceil(Math.max(...priceEls.map((el) => el.getBoundingClientRect().width)));
          if (maxPriceWidth > 0) {
            priceEls.forEach((el) => {
              el.style.width = maxPriceWidth + 'px';
            });
          }
        }

        resultEl.querySelectorAll('.sh-offer-title-wrap').forEach((wrap) => {
          const inner = wrap.querySelector('.sh-offer-title-inner');
          if (!inner) return;
          const diff = inner.scrollWidth - wrap.clientWidth;
          if (diff > 2) {
            inner.style.setProperty('--sh-scroll', `-${diff + 8}px`);
            inner.classList.add('sh-marquee');
          }
        });
      } catch (_) {
        resultEl.innerHTML = `<div class="sh-sub" style="margin-top:8px; color:#f06565;">Сервер недоступен (${getServerUrl()}).</div>`;
      } finally {
        btn.disabled = false;
        btn.textContent = 'Обновить';
      }
    });
  }

  function hideUnsupportedLanguageNotice(voiceovers) {
    if (!voiceovers.some((v) => v.status === 'released')) return;
    const note = document.getElementById('purchase_note');
    if (!note) return;
    const text = note.textContent.toLowerCase();
    if (
      text.includes('не поддерживается') ||
      text.includes('не поддерживает ваш язык') ||
      text.includes('not available in your language') ||
      text.includes('unsupported')
    ) {
      note.style.display = 'none';
    }
  }

  function updateRecommendationReason(voiceovers) {
    if (!voiceovers || !voiceovers.some((v) => v.status === 'released')) return;
    const reasons = document.querySelectorAll('.reason.against, .reason.no, .recommendation_reasons .reason');
    for (const reason of reasons) {
      if (reason.dataset.shUpdated === '1') continue;
      const text = reason.textContent.toLowerCase();
      if (
        text.includes('недоступно на ваших языках') ||
        text.includes('not available in your languages') ||
        text.includes('not in your languages')
      ) {
        reason.classList.remove('against', 'no');
        reason.classList.add('for');
        reason.dataset.shUpdated = '1';
        const link = reason.querySelector('a');
        if (link && link.parentElement === reason) {
          reason.innerHTML = 'Есть живая русская озвучка';
        } else {
          reason.textContent = 'Есть живая русская озвучка';
        }
      }
    }
  }

  function formatHltbHours(val) {
    if (val == null || !Number.isFinite(Number(val)) || Number(val) <= 0) return '';
    const num = Number(val);
    if (num >= 10) return `${Math.round(num)} ч.`;
    const rounded = Math.round(num * 10) / 10;
    return `${String(rounded).replace('.', ',')} ч.`;
  }

  function buildHltbSummary(data) {
    const main = formatHltbHours(data.main_story);
    const extras = formatHltbHours(data.main_extras);
    const comp = formatHltbHours(data.completionist);
    if (main && extras) return `~${main} (доп. ~${extras})`;
    if (main) return `~${main}`;
    if (extras) return `~${extras}`;
    if (comp) return `100%: ~${comp}`;
    return '';
  }

  function buildHltbTooltip(data) {
    const parts = [];
    if (data.main_story) parts.push(`сюжет ~${formatHltbHours(data.main_story)}`);
    if (data.main_extras) parts.push(`с доп. ~${formatHltbHours(data.main_extras)}`);
    if (data.completionist) parts.push(`на 100% ~${formatHltbHours(data.completionist)}`);
    return `HowLongToBeat: ${parts.join(' · ')}`;
  }

  function findStoreMetaAnchor() {
    const devRows = document.querySelectorAll('.glance_ctn_responsive_left .dev_row');
    if (devRows.length) return devRows[devRows.length - 1];
    return document.querySelector('.glance_ctn_responsive_left .release_date, .glance_ctn_responsive_left .user_reviews');
  }

  function fillHltbSummaryEl(summaryEl, appid, data) {
    if (data && data.found) {
      const text = buildHltbSummary(data);
      const tip = buildHltbTooltip(data);
      if (data.hltb_url) {
        summaryEl.innerHTML = `<a class="sh-hltb-link" href="${data.hltb_url}" target="_blank" rel="noopener noreferrer" data-sh-tip="${tip.replace(/"/g, '&quot;')}">${text}</a>`;
      } else {
        summaryEl.innerHTML = `<span data-sh-tip="${tip.replace(/"/g, '&quot;')}">${text}</span>`;
      }
      return;
    }

    if (data && data.cached && data.status === 'not_found') {
      summaryEl.innerHTML = '<span class="sh-hltb-muted">Нет данных на HowLongToBeat</span>';
      return;
    }

    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'sh-hltb-btn';
    btn.textContent = data && data.error ? 'Ошибка · Повторить' : 'Показать';
    btn.addEventListener('click', async () => {
      btn.disabled = true;
      btn.textContent = 'Загрузка…';
      try {
        const fetched = await fetchJson(`/api/hltb/${appid}?fetch=true`);
        fillHltbSummaryEl(summaryEl, appid, fetched);
      } catch (_) {
        fillHltbSummaryEl(summaryEl, appid, { error: true });
      }
    });
    summaryEl.innerHTML = '';
    summaryEl.appendChild(btn);
  }

  async function initHltbStoreRow(appid) {
    if (document.getElementById('sh-hltb-row')) return;
    const anchor = findStoreMetaAnchor();
    if (!anchor || !anchor.parentNode) return;

    let data = null;
    try {
      data = await fetchJson(`/api/hltb/${appid}`);
    } catch (_) {
      return;
    }

    if (document.getElementById('sh-hltb-row')) return;
    // Если уже проверяли раньше и игры нет на HLTB — не захламляем карточку
    if (data && data.cached && data.status === 'not_found') return;

    const row = document.createElement('div');
    row.id = 'sh-hltb-row';
    row.className = 'dev_row sh-hltb-row';
    row.innerHTML = '<div class="subtitle column">Прохождение:</div><div class="summary column"></div>';
    const summaryEl = row.querySelector('.summary');
    fillHltbSummaryEl(summaryEl, appid, data);
    anchor.parentNode.insertBefore(row, anchor.nextSibling);
  }

  let appPageInitDone = false;
  let hltbInitDone = false;
  let cachedAppVoiceovers = null;
  async function initAppPage() {
    const appid = getAppIdFromUrl();
    if (!appid) return;

    if (!hltbInitDone && findStoreMetaAnchor()) {
      hltbInitDone = true;
      initHltbStoreRow(appid);
    }

    if (cachedAppVoiceovers) {
      markLanguageTable(cachedAppVoiceovers);
      hideUnsupportedLanguageNotice(cachedAppVoiceovers);
      updateRecommendationReason(cachedAppVoiceovers);
    }

    if (appPageInitDone) return;
    const purchaseArea = document.querySelector('#game_area_purchase, .game_area_purchase_game_wrapper');
    if (!purchaseArea) return;
    appPageInitDone = true;

    renderPricePanel(appid, purchaseArea);

    try {
      const voiceovers = await fetchJson(`/api/voiceovers?appid=${appid}`);
      if (Array.isArray(voiceovers) && voiceovers.length > 0) {
        cachedAppVoiceovers = voiceovers;
        renderVoiceoverBanner(voiceovers, purchaseArea);
        markLanguageTable(voiceovers);
        hideUnsupportedLanguageNotice(voiceovers);
        updateRecommendationReason(voiceovers);
      }
    } catch (_) {}
  }

  async function bootstrap() {
    injectStyles();
    setupTooltip();
    const rateInfo = await getRate();
    convertPricesOnPage(rateInfo);
    await initAppPage();

    let timer = null;
    const observer = new MutationObserver(() => {
      if (timer) return;
      timer = setTimeout(() => {
        timer = null;
        convertPricesOnPage(rateInfo);
        initAppPage();
      }, 250);
    });
    observer.observe(document.body, { childList: true, subtree: true });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', bootstrap);
  } else {
    bootstrap();
  }
})();
