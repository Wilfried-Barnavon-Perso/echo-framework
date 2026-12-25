/**
 * ECHO Documentation - nav.js v6.68.4.1
 * Génération sidebar + TOC dynamique imbriqué.
 * Aucun style inline - pilotage exclusif par classes CSS (style.css).
 */
document.addEventListener('DOMContentLoaded', () => {

  /* ============================================================
     0. MOBILE HEADER & OVERLAY
     ============================================================ */
  const mobileHeader = document.createElement('div');
  mobileHeader.className = 'mobile-header';
  mobileHeader.innerHTML = '<button class="menu-toggle">☰</button><span>ECHO v6 Docs</span>';
  document.body.prepend(mobileHeader);

  const sidebarOverlay = document.createElement('div');
  sidebarOverlay.className = 'sidebar-overlay';
  document.body.appendChild(sidebarOverlay);

  const menuBtn = mobileHeader.querySelector('.menu-toggle');
  menuBtn.addEventListener('click', () => {
    document.querySelector('.sidebar')?.classList.add('open');
    sidebarOverlay.classList.add('active');
  });

  sidebarOverlay.addEventListener('click', () => {
    document.querySelector('.sidebar')?.classList.remove('open');
    sidebarOverlay.classList.remove('active');
  });

  /* ============================================================
     1. GÉNÉRATION DE LA SIDEBAR
     ============================================================ */
  const sidebar = document.querySelector('.sidebar');
  if (sidebar) {
    const currentPage = window.location.pathname.split('/').pop() || 'index.html';
    const navItems = [
  {
    title: "Pôle I - Cortex Cognitif",
    items: [
      { text: "Accueil", href: "index.html" },
      { text: "1. Fondations & Philosophie", href: "01_fondations.html" },
      { text: "2. Manuel Utilisateur", href: "02_manuel_utilisateur.html" },
      { text: "3. Exemples de Prompts", href: "03_exemples_prompts.html" },
      { text: "4. Tutoriel Pratique", href: "04_tutoriel_pratique.html" },
      { text: "5. High-Level Design (HLD)", href: "05_hld_architecture.html" },
      { text: "6. Moteurs IA, Routage & Quotas", href: "06_communication_gemini.html" },
      { text: "7. Écosystème HUD & UI", href: "07_hud_ui.html" },
      { text: "8. La Cognition", href: "08_cerveau_cognitif.html" },
      { text: "8b. Side-Chat & Contexte Long", href: "24_side_chat_contexte.html" },
      { text: "9. L'Arsenal des Outils", href: "09_arsenal_outils.html" },
      { text: "10. Planification & Exécution", href: "10_planification_execution.html" },
      { text: "10b. Terminaux, SFTP & Bureau Distant", href: "25_terminaux_sftp_bureau.html" },
      { text: "11. Recherche & Navigation", href: "11_recherche_navigation.html" },
      { text: "12. Édition & Visuel", href: "12_edition_visuelle.html" },
      { text: "13. Mémoire & Actions", href: "13_memoire_actions.html" },
      { text: "14. Agents & Automatisation", href: "14_agents_automatisation.html" }
    ]
  },
  {
    title: "Pôle II - Topologie d'Infrastructure",
    items: [
      { text: "15. Déploiement & Infra", href: "15_deploiement.html" },
      { text: "16. Périphériques & Infra", href: "16_infrastructure_globale.html" },
      { text: "16b. Gouvernance, Audit & Évaluations", href: "26_gouvernance_observabilite_evals.html" },
      { text: "17. Inférence Locale (Edge)", href: "17_edge_inference.html" },
      { text: "18. Annexes Techniques", href: "18_annexes.html" },
      { text: "19. Crédits", href: "19_credits.html" },
      { text: "20. Registre d'Audit", href: "20_registre_audit.html" },
      { text: "21. Mentions Légales & CGU", href: "21_mentions_legales.html" },
      { text: "22. HOWTO : Créer un moteur IA", href: "22_howto_engines.html" },
      { text: "23. Registre des Risques (AI Act)", href: "23_registre_risques.html" }
    ]
  }
];

    let html = `
      <div class="logo-container">
        <img src="logo-echo-medium.png" alt="ECHO Logo">
      </div>
      <h2>ECHO v6</h2>
      <div class="lang-selector-container notranslate" id="lang-selector-container">
        <select id="lang-select" class="lang-select" aria-label="Language">
          <optgroup label="ECHO (Official)">
            <option value="fr">FR — Français</option>
            <option value="en">EN — English</option>
            <option value="es">ES — Español</option>
            <option value="de">DE — Deutsch</option>
            <option value="it">IT — Italiano</option>
            <option value="pt">PT — Português</option>
          </optgroup>
          <optgroup label="Other languages">
            <option value="nl">NL — Nederlands</option>
            <option value="pl">PL — Polski</option>
            <option value="ja">JA — 日本語</option>
            <option value="ko">KO — 한국어</option>
            <option value="zh-CN">ZH — 中文</option>
            <option value="ar">AR — العربية</option>
          </optgroup>
        </select>
      </div>
      <div id="google_translate_element" class="gt-hidden-mount"></div>
      <nav>`;

    navItems.forEach(pole => {
      html += `<div class="nav-pole-title">${pole.title}</div><ul>`;
      pole.items.forEach(item => {
        const isActive    = currentPage === item.href;
        const isSubActive = item.sub && item.sub.some(s => s.href === currentPage);
        const showSub     = isActive || isSubActive;

        html += `<li><a href="${item.href}" class="${isActive ? 'active' : ''}">${item.text}</a>`;
        if (item.sub) {
          html += `<ul class="sub-nav${showSub ? '' : ' hidden'}">`;
          item.sub.forEach(subItem => {
            const isSubItemActive = currentPage === subItem.href;
            html += `<li><a href="${subItem.href}" class="${isSubItemActive ? 'active' : ''}">${subItem.text}</a></li>`;
          });
          html += `</ul>`;
        }
        html += `</li>`;
      });
      html += `</ul>`;
    });

    sidebar.innerHTML = html + `</nav>`;
  }

  /* ============================================================
     2. GÉNÉRATION DU SOMMAIRE DYNAMIQUE IMBRIQUÉ (TOC)
     ============================================================ */
  const main = document.querySelector('main');
  if (!main) return;

  // Sauvegarde du code source Mermaid des encarts <details> et re-rendu à l'ouverture
  document.querySelectorAll('.mermaid').forEach(el => {
    if (!el.getAttribute('data-mermaid-src')) {
      el.setAttribute('data-mermaid-src', el.textContent.trim());
    }
  });
  document.querySelectorAll('details').forEach(det => {
    det.addEventListener('toggle', async () => {
      if (!det.open) return;
      const hiddenMermaids = det.querySelectorAll('.mermaid');
      if (!hiddenMermaids.length) return;
      try {
        const mod = await import('https://cdn.jsdelivr.net/npm/mermaid@10/dist/mermaid.esm.min.mjs');
        const mermaid = mod.default;
        for (const m of hiddenMermaids) {
          const g = m.querySelector('svg g');
          if (!m.querySelector('svg') || (g && g.children.length === 0)) {
            const src = m.getAttribute('data-mermaid-src');
            if (src) {
              m.removeAttribute('data-processed');
              m.textContent = src;
            }
          }
        }
        await mermaid.run({ nodes: Array.from(hiddenMermaids) });
      } catch (_) {}
    });
  });

  // Collecte tous les h2 et h3 du tronc utilisateur (exclut .card et <details class="tech-spec">)
  const headings = Array.from(main.querySelectorAll('h2, h3')).filter(
    h => !h.closest('details.tech-spec') && !h.closest('.card')
  );
  const techDetails = main.querySelector('details.tech-spec');

  if (headings.length >= 2 || (headings.length >= 1 && techDetails)) {

  // Injection de la div TOC dans le DOM
  const tocEl = document.createElement('nav');
  tocEl.id = 'page-toc';
  tocEl.setAttribute('aria-label', 'Sommaire');

  // Slug URL-safe depuis le texte
  const toSlug = (text) =>
    text.toLowerCase()
        .normalize('NFD').replace(/[\u0300-\u036f]/g, '') // Suppression accents
        .replace(/[^a-z0-9\s-]/g, '')
        .trim().replace(/\s+/g, '-');

  let tocHTML = '<h3>Sommaire</h3><ol>';
  let hasOpenH2 = false;
  let currentSubList = false;

  headings.forEach(heading => {
    if (!heading.id) {
      heading.id = toSlug(heading.textContent);
    }
    const text = heading.textContent.trim();
    const id   = heading.id;

    if (heading.tagName === 'H2') {
      if (currentSubList) {
        tocHTML += '</ol>';
        currentSubList = false;
      }
      if (hasOpenH2) {
        tocHTML += '</li>';
      }
      tocHTML += `<li><a href="#${id}">${text}</a>`;
      hasOpenH2 = true;
    } else if (heading.tagName === 'H3') {
      if (!hasOpenH2) {
        tocHTML += `<li><a href="#${id}">${text}</a></li>`;
        return;
      }
      if (!currentSubList) {
        tocHTML += '<ol class="toc-sub">';
        currentSubList = true;
      }
      tocHTML += `<li><a href="#${id}">${text}</a></li>`;
    }
  });
  if (currentSubList) tocHTML += '</ol>';
  if (hasOpenH2) tocHTML += '</li>';

  if (techDetails) {
    if (!techDetails.id) techDetails.id = 'dossier-ingenierie';
    tocHTML += `<li><a href="#${techDetails.id}" data-open-details="true">⚙️ Dossier d'Ingénierie</a></li>`;
  }
  tocHTML += '</ol>';

  tocEl.innerHTML = tocHTML;
  document.body.appendChild(tocEl);

  tocEl.addEventListener('click', (e) => {
    const link = e.target.closest('a[data-open-details="true"]');
    if (link && techDetails) {
      techDetails.open = true;
    }
  });

  /* ---- Surlignage de la section active au scroll ---- */
  const tocLinks = tocEl.querySelectorAll('a');
  const headingEls = techDetails ? [...headings, techDetails] : headings;

  const observer = new IntersectionObserver(
    (entries) => {
      entries.forEach(entry => {
        if (entry.isIntersecting) {
          tocLinks.forEach(l => l.classList.remove('toc-active'));
          const active = tocEl.querySelector(`a[href="#${entry.target.id}"]`);
          if (active) active.classList.add('toc-active');
        }
      });
    },
    { rootMargin: '-10% 0px -80% 0px', threshold: 0 }
  );
  headingEls.forEach(h => observer.observe(h));
  } // Fin du bloc TOC

  /* ============================================================
     3. MOTEUR ZOOM UNIVERSEL (Mermaid + SVG + Images)
     ============================================================ */
  const modal = document.createElement('div');
  modal.className = 'modal-overlay';
  modal.innerHTML = `
    <div class="zoom-control">
      <label id="zoom-label">140%</label>
      <input type="range" id="zoom-slider" min="50" max="300" value="140">
    </div>
    <span class="modal-close">&times;</span>
    <div class="modal-content"><div id="modal-svg-container"></div></div>`;
  document.body.appendChild(modal);

  const modalContent     = modal.querySelector('.modal-content');
  const modalSvgContainer = modal.querySelector('#modal-svg-container');
  const closeBtn         = modal.querySelector('.modal-close');
  const zoomSlider       = modal.querySelector('#zoom-slider');
  const zoomLabel        = modal.querySelector('#zoom-label');

  let isDragging = false;
  let startX, startY, scrollLeft, scrollTop;

  const updateZoom = (val) => {
    const factor = val / 100;
    zoomLabel.innerText = val + '%';
    const target = modalSvgContainer.querySelector('svg, img');
    if (!target) return;
    const cx = (modal.scrollLeft + window.innerWidth  / 2) / modalContent.offsetWidth;
    const cy = (modal.scrollTop  + window.innerHeight / 2) / modalContent.offsetHeight;
    target.style.transform = `scale(${factor})`;
    setTimeout(() => {
      modal.scrollLeft = cx * modalContent.offsetWidth  - window.innerWidth  / 2;
      modal.scrollTop  = cy * modalContent.offsetHeight - window.innerHeight / 2;
    }, 0);
  };

  const openModal = (element) => {
    let content = '';
    if (element.tagName === 'svg' || element.querySelector('svg')) {
      const svg = (element.tagName === 'svg' ? element : element.querySelector('svg')).cloneNode(true);
      svg.removeAttribute('width');
      svg.removeAttribute('height');
      svg.style.width  = '80vw';
      svg.style.height = 'auto';
      content = svg.outerHTML;
    } else if (element.tagName === 'IMG') {
      content = `<img src="${element.src}" style="width:80vw;height:auto;" alt="">`;
    }
    if (!content) return;
    modalSvgContainer.innerHTML = content;
    modal.style.display = 'block';
    document.body.style.overflow = 'hidden';
    zoomSlider.value = 140;
    updateZoom(140);
    setTimeout(() => {
      modal.scrollLeft = (modalContent.offsetWidth  - window.innerWidth)  / 2;
      modal.scrollTop  = (modalContent.offsetHeight - window.innerHeight) / 2;
    }, 10);
  };

  const closeModal = () => {
    modal.style.display = 'none';
    document.body.style.overflow = '';
    modalSvgContainer.innerHTML = '';
  };

  zoomSlider.addEventListener('input', (e) => updateZoom(e.target.value));

  // Drag-to-pan
  modal.addEventListener('mousedown', (e) => {
    if (e.target.closest('.modal-close') || e.target.closest('.zoom-control')) return;
    isDragging = true;
    startX = e.pageX - modal.offsetLeft;
    startY = e.pageY - modal.offsetTop;
    scrollLeft = modal.scrollLeft;
    scrollTop  = modal.scrollTop;
  });
  modal.addEventListener('mouseleave', () => isDragging = false);
  modal.addEventListener('mouseup',    () => isDragging = false);
  modal.addEventListener('mousemove',  (e) => {
    if (!isDragging) return;
    e.preventDefault();
    const x = e.pageX - modal.offsetLeft;
    const y = e.pageY - modal.offsetTop;
    modal.scrollLeft = scrollLeft - (x - startX);
    modal.scrollTop  = scrollTop  - (y - startY);
  });

  // Clic pour ouvrir (mermaid-wrapper, svg-diagram, images)
  document.addEventListener('click', (e) => {
    if (modal.style.display === 'block') return;
    const wrapper = e.target.closest('.mermaid-wrapper, .svg-diagram');
    if (wrapper) { openModal(wrapper); return; }
    if (e.target.tagName === 'IMG' && !e.target.closest('.sidebar')) openModal(e.target);
  });

  closeBtn.addEventListener('click', (e) => { e.stopPropagation(); closeModal(); });
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape') closeModal(); });

  /* ============================================================
     4. MOTEUR DE TRADUCTION (Google Translate)
     ============================================================ */
  document.querySelectorAll('pre, code, kbd, samp').forEach((el) => {
    el.setAttribute('translate', 'no');
    el.classList.add('notranslate');
  });

  const SUPPORTED_LANGS = ['fr', 'en', 'es', 'de', 'it', 'pt', 'nl', 'pl', 'ja', 'ko', 'zh-CN', 'ar'];

  function hideLangSelector() {
    const container = document.getElementById('lang-selector-container');
    if (container) {
      container.classList.add('is-hidden');
    }
  }

  window.googleTranslateElementInit = function() {
    window.__echoGtReady = true;
    new google.translate.TranslateElement({
      pageLanguage: 'fr',
      includedLanguages: SUPPORTED_LANGS.join(','),
      autoDisplay: false
    }, 'google_translate_element');
  };

  const gtScript = document.createElement('script');
  gtScript.type = 'text/javascript';
  // URL absolue obligatoire (https:) pour éviter les échecs sous file:///
  gtScript.src = 'https://translate.google.com/translate_a/element.js?cb=googleTranslateElementInit';
  gtScript.onerror = hideLangSelector;
  gtScript.addEventListener('error', hideLangSelector);
  document.head.appendChild(gtScript);

  if (navigator.onLine === false) {
    hideLangSelector();
  } else {
    setTimeout(() => {
      if (!window.__echoGtReady && (typeof window.google === 'undefined' || !window.google.translate)) {
        hideLangSelector();
      }
    }, 8000);
  }

  const langSelect = document.getElementById('lang-select');
  if (langSelect) {
    const cookieMatch = document.cookie.match(/googtrans=\/fr\/([a-zA-Z-]+)/);
    const hashMatch = window.location.hash.match(/googtrans\(fr\|([a-zA-Z-]+)\)/);
    const detectedLang = (hashMatch && hashMatch[1]) || (cookieMatch && cookieMatch[1]) || 'fr';
    if (SUPPORTED_LANGS.includes(detectedLang)) {
      langSelect.value = detectedLang;
    }

    langSelect.addEventListener('change', () => {
      const targetLang = langSelect.value;
      if (targetLang === 'fr') {
        document.cookie = 'googtrans=; expires=Thu, 01 Jan 1970 00:00:00 UTC; path=/;';
        document.cookie = 'googtrans=; expires=Thu, 01 Jan 1970 00:00:00 UTC;';
        if (location.hostname) {
          const hostParts = location.hostname.split('.');
          for (let i = 0; i < hostParts.length; i++) {
            const domain = hostParts.slice(i).join('.');
            document.cookie = 'googtrans=; expires=Thu, 01 Jan 1970 00:00:00 UTC; domain=' + domain + '; path=/;';
            document.cookie = 'googtrans=; expires=Thu, 01 Jan 1970 00:00:00 UTC; domain=.' + domain + '; path=/;';
          }
        }
        // Force URL without hash to clear Google Translate state completely
        window.history.replaceState({}, document.title, window.location.pathname + window.location.search);
        window.location.reload();
      } else if (SUPPORTED_LANGS.includes(targetLang)) {
        document.cookie = `googtrans=/fr/${targetLang}; path=/`;
        if (location.hostname) {
          document.cookie = `googtrans=/fr/${targetLang}; domain=${location.hostname}; path=/`;
        }
        window.location.hash = '#googtrans(fr|' + targetLang + ')';
        window.location.reload();
      }
    });
  }
});
