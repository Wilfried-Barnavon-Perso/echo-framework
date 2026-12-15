# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Visuals Engine Configuration
author: Wilfried BARNAVON
version: 6.47.4.1
description: Composant système interne : ECHO Visuals Engine Configuration.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.47.4.1: Remplacement de leaflet par map (MapLibre GL JS 4.7.1 + OpenFreeMap, alias rétrocompatible leaflet), verrou data-echo-visual-loading sur echarts/map/bio et extraction PDB tolérante + watchdog 8s sur bio.
# 6.47.2.1: Suppression du moteur wavedrom (passage du catalogue de 10 à 9 moteurs).
# 6.47.1.1: Remplacement des tuiles OSM directes par CARTO Basemaps Voyager (subdomains abcd, maxZoom 20, crossOrigin: true) dans le moteur leaflet pour éviter le blocage 403 sans Referer en iframe sandboxée.
# 6.46.6.1: Ajout du moteur libre html (CSP fermée, exécution JS locale isolée sans sous-iframe) et rationalisation du catalogue de 17 à 10 moteurs (suppression de gantt, sketch, vega, cytoscape, timeline, bpmn, aframe, astro).
# 5.237.19.1: Activation de crossOrigin: true sur les tuiles OpenStreetMap et recalcul map.invalidateSize() sur resize dans le moteur leaflet.

class VisualEngine:
    @staticmethod
    def get_config(moteur: str, payload: str, cdn_timeout_ms: int = 5000) -> dict:
        """
        Registre universel des moteurs de rendu ECHO.
        Version 5.9 : Correction critique de la syntaxe (échappement des accolades).
        """
        moteur = moteur.lower()
        max_retries = max(1, cdn_timeout_ms // 100)
        
        configs = {
            # --- 1. MINDMAPS (MARKMAP) ---
            "markmap": {
                "scripts": ["https://cdn.jsdelivr.net/npm/d3@7", "https://cdn.jsdelivr.net/npm/markmap-view", "https://cdn.jsdelivr.net/npm/markmap-lib"],
                "container": f'''
                    <style>
                        .markmap-node {{ font-size: 14px; fill: #1e293b !important; font-weight: 500; }}
                        .markmap-link {{ stroke: #94a3b8 !important; stroke-width: 1.5px; }}
                        .markmap-node-circle {{ fill: #0ea5e9 !important; stroke: #0284c7 !important; }}
                        #visual-target {{ width: 100%; height: 500px; overflow: hidden; background: #ffffff; display: block; }}
                    </style>
                    <div id="visual-payload" style="display:none;">{payload}</div>
                    <svg id="visual-target"></svg>
                ''',
                "init": f"""
                    const b64 = document.getElementById('visual-payload').textContent;
                    const rawData = new TextDecoder('utf-8').decode(Uint8Array.from(atob(b64), c => c.charCodeAt(0)));
                    
                    let retries = 0;
                    const maxRetries = {max_retries};
                    const run = () => {{
                        const target = document.getElementById('visual-target');
                        if (!target) return;
                        
                        if (window.markmap && typeof window.markmap.Transformer !== 'undefined') {{
                            target.innerHTML = ''; 
                            const {{ Transformer, Markmap }} = window.markmap;
                            const {{ root }} = new Transformer().transform(rawData);
                            Markmap.create(target, null, root);
                        }} else if (retries < maxRetries) {{
                            retries++; setTimeout(run, 100);
                        }}
                    }};
                    run();
                """
            },

            # --- 2. DIAGRAMMES (MERMAID) ---
            "mermaid": {
                "scripts": ["https://cdn.jsdelivr.net/npm/mermaid@11/dist/mermaid.min.js"],
                "container": f'<div id="visual-payload" style="display:none;">{payload}</div><div id="visual-target" class="mermaid" style="width:100%; height:auto; min-height:400px; background:#ffffff; display:flex; justify-content:center;"></div>',
                "init": f"""
                    const uid = 'mermaid-' + Date.now();
                    let retries = 0;
                    const maxRetries = {max_retries};
                    const run = () => {{
                        const target = document.getElementById('visual-target');
                        if (!target) return;
                        
                        if (typeof mermaid !== 'undefined') {{
                            target.innerHTML = ''; 
                            mermaid.initialize({{ startOnLoad: false, theme: 'default', securityLevel: 'loose' }});
                            const b64 = document.getElementById('visual-payload').textContent;
                            const rawData = new TextDecoder('utf-8').decode(Uint8Array.from(atob(b64), c => c.charCodeAt(0)));
                            mermaid.render(uid, rawData).then(({{svg}}) => {{ 
                                target.innerHTML = svg; 
                                const svgEl = target.querySelector('svg');
                                if(svgEl) {{ svgEl.style.maxWidth = '100%'; svgEl.style.height = 'auto'; }}
                            }}).catch(err => {{ console.error("Mermaid Error:", err); }});
                        }} else if (retries < maxRetries) {{
                            retries++; setTimeout(run, 100);
                        }}
                    }};
                    run();
                """
            },

            # --- 3. GRAPHIQUES (ECHARTS) ---
            "echarts": {
                "scripts": [
                    "https://cdn.jsdelivr.net/npm/echarts@5/dist/echarts.min.js",
                    "https://cdn.jsdelivr.net/npm/echarts-gl@2/dist/echarts-gl.min.js",
                ],
                "container": f'<div id="visual-payload" style="display:none;">{payload}</div><div id="visual-target" style="width:100%; height:500px; background:#ffffff;"></div>',
                "init": f"""
                    let retries = 0;
                    const maxRetries = {max_retries};
                    const run = () => {{
                        const target = document.getElementById('visual-target');
                        if (!target) return;
                        
                        if (typeof echarts !== 'undefined') {{
                            let done = false;
                            const markDone = () => {{
                                if (!done) {{
                                    done = true;
                                    target.removeAttribute('data-echo-visual-loading');
                                }}
                            }};
                            try {{
                                target.setAttribute('data-echo-visual-loading', '1');
                                const b64 = document.getElementById('visual-payload').textContent;
                                const rawData = new TextDecoder('utf-8').decode(Uint8Array.from(atob(b64), c => c.charCodeAt(0)));
                                const chart = echarts.init(target);
                                chart.on('finished', markDone);
                                setTimeout(markDone, 2000);
                                chart.setOption(JSON.parse(rawData));
                                window.addEventListener('resize', () => chart.resize());
                            }} catch (err) {{
                                markDone();
                                console.error("ECharts Error:", err);
                                target.innerHTML = "⚠️ Erreur ECharts : " + err.message;
                            }}
                        }} else if (retries < maxRetries) {{
                            retries++; setTimeout(run, 100);
                        }}
                    }};
                    run();
                """
            },

            # --- 4. CARTOGRAPHIE (MAPLIBRE GL JS + OPENFREEMAP) ---
            "map": {
                "scripts": [
                    "https://cdn.jsdelivr.net/npm/maplibre-gl@4.7.1/dist/maplibre-gl.css",
                    "https://cdn.jsdelivr.net/npm/maplibre-gl@4.7.1/dist/maplibre-gl.js"
                ],
                "container": f'<div id="visual-payload" style="display:none;">{payload}</div><div id="visual-target" style="width:100%; height:520px; background:#f8fafc; position:relative;"></div>',
                "init": f"""
                    let retries = 0;
                    const maxRetries = {max_retries};
                    const run = () => {{
                        const target = document.getElementById('visual-target');
                        if (!target) return;

                        if (typeof maplibregl !== 'undefined') {{
                            target.setAttribute('data-echo-visual-loading', '1');
                            let loadDone = false;
                            const markDone = () => {{
                                if (!loadDone) {{
                                    loadDone = true;
                                    target.removeAttribute('data-echo-visual-loading');
                                }}
                            }};
                            const loadTimer = setTimeout(markDone, 6000);
                            try {{
                                const b64 = document.getElementById('visual-payload').textContent;
                                const rawData = new TextDecoder('utf-8').decode(Uint8Array.from(atob(b64), c => c.charCodeAt(0)));
                                const data = JSON.parse(rawData);

                                const styleUrl = 'https://tiles.openfreemap.org/styles/' + (['liberty', 'positron', 'bright', 'dark'].includes(data.style) ? data.style : 'liberty');
                                const initCenter = (Array.isArray(data.center) && data.center.length >= 2 && !isNaN(Number(data.center[0])) && !isNaN(Number(data.center[1])))
                                    ? [Number(data.center[1]), Number(data.center[0])]
                                    : [2.3522, 46.6033];

                                const map = new maplibregl.Map({{
                                    container: target,
                                    style: styleUrl,
                                    center: initCenter,
                                    zoom: typeof data.zoom === 'number' ? data.zoom : 5,
                                    preserveDrawingBuffer: true
                                }});
                                map.addControl(new maplibregl.NavigationControl(), 'top-right');

                                map.on('load', () => {{
                                    const bounds = new maplibregl.LngLatBounds();
                                    let pointsCount = 0;

                                    if (Array.isArray(data.polylines)) {{
                                        data.polylines.forEach((p, idx) => {{
                                            if (p && Array.isArray(p.points) && p.points.length >= 2) {{
                                                const coords = p.points
                                                    .map(pt => (Array.isArray(pt) && pt.length >= 2) ? [Number(pt[1]), Number(pt[0])] : null)
                                                    .filter(pt => pt && !isNaN(pt[0]) && !isNaN(pt[1]));
                                                if (coords.length >= 2) {{
                                                    coords.forEach(c => {{
                                                        bounds.extend(c);
                                                        pointsCount++;
                                                    }});
                                                    const srcId = 'echo-polyline-src-' + idx;
                                                    const lyrId = 'echo-polyline-lyr-' + idx;
                                                    map.addSource(srcId, {{
                                                        type: 'geojson',
                                                        data: {{
                                                            type: 'Feature',
                                                            properties: {{ label: p.label || '' }},
                                                            geometry: {{ type: 'LineString', coordinates: coords }}
                                                        }}
                                                    }});
                                                    const paint = {{
                                                        'line-color': p.color || '#2563eb',
                                                        'line-width': 4,
                                                        'line-opacity': 0.9
                                                    }};
                                                    if (p.dashed) {{
                                                        paint['line-dasharray'] = [2, 2];
                                                    }}
                                                    map.addLayer({{
                                                        id: lyrId,
                                                        type: 'line',
                                                        source: srcId,
                                                        layout: {{ 'line-join': 'round', 'line-cap': 'round' }},
                                                        paint: paint
                                                    }});
                                                }}
                                            }}
                                        }});
                                    }}

                                    if (Array.isArray(data.markers)) {{
                                        data.markers.forEach(m => {{
                                            if (m && typeof m.lat === 'number' && typeof m.lng === 'number') {{
                                                const lngLat = [m.lng, m.lat];
                                                bounds.extend(lngLat);
                                                pointsCount++;
                                                const mk = new maplibregl.Marker({{ color: m.color || '#2563eb' }}).setLngLat(lngLat);
                                                const popupText = m.popup || m.label;
                                                if (popupText) {{
                                                    mk.setPopup(new maplibregl.Popup({{ offset: 25 }}).setText(String(popupText)));
                                                }}
                                                mk.addTo(map);
                                            }}
                                        }});
                                    }}

                                    if (pointsCount >= 2) {{
                                        map.fitBounds(bounds, {{ padding: 55, maxZoom: 15, duration: 0 }});
                                    }} else if (pointsCount === 1 && !data.center) {{
                                        map.jumpTo({{ center: bounds.getCenter(), zoom: typeof data.zoom === 'number' ? data.zoom : 13 }});
                                    }}
                                }});

                                map.once('idle', () => {{
                                    clearTimeout(loadTimer);
                                    markDone();
                                }});
                                window.addEventListener('resize', () => map.resize());
                            }} catch (err) {{
                                clearTimeout(loadTimer);
                                markDone();
                                console.error("MapLibre Error:", err);
                                target.innerHTML = "⚠️ Erreur Carte : " + err.message;
                            }}
                        }} else if (retries < maxRetries) {{
                            retries++; setTimeout(run, 100);
                        }}
                    }};
                    run();
                """
            },

            # --- 6. CHIMIE (CHEM) ---
            "chem": {
                "scripts": ["https://unpkg.com/smiles-drawer@2.0.1/dist/smiles-drawer.min.js"],
                "container": f'<div id="visual-payload" style="display:none;">{payload}</div><div style="width:100%; min-height:400px; display:flex; justify-content:center; align-items:center; background:#ffffff;"><canvas id="visual-target" width="600" height="400" style="max-width:100%; height:auto;"></canvas></div>',
                "init": f"""
                    let retries = 0;
                    const maxRetries = {max_retries};
                    const run = () => {{
                        if (typeof SmilesDrawer !== 'undefined') {{
                            const b64 = document.getElementById('visual-payload').textContent;
                            const rawData = new TextDecoder('utf-8').decode(Uint8Array.from(atob(b64), c => c.charCodeAt(0)));
                            const options = {{ width: 600, height: 400, theme: 'light' }};
                            const drawer = new SmilesDrawer.Drawer(options);
                            SmilesDrawer.parse(rawData, (tree) => {{ 
                                drawer.draw(tree, 'visual-target', 'light', false); 
                            }}, (err) => {{ console.error("SmilesDrawer Error:", err); }});
                        }} else if (retries < maxRetries) {{
                            retries++; setTimeout(run, 100); 
                        }}
                    }};
                    run();
                """
            },

            # --- 7. SCIENCE (PLOTLY) ---
            "science": {
                "scripts": ["https://cdn.plot.ly/plotly-2.33.0.min.js"],
                "container": f'<div id="visual-payload" style="display:none;">{payload}</div><div id="visual-target" style="width:100%; height:500px; background:#ffffff;"></div>',
                "init": f"""
                    let retries = 0;
                    const maxRetries = {max_retries};
                    const run = () => {{
                        if (typeof Plotly !== 'undefined') {{
                            const target = document.getElementById('visual-target');
                            target.innerHTML = '';
                            const b64 = document.getElementById('visual-payload').textContent;
                            const rawData = new TextDecoder('utf-8').decode(Uint8Array.from(atob(b64), c => c.charCodeAt(0)));
                            const data = JSON.parse(rawData);
                            Plotly.newPlot('visual-target', data.data || data, data.layout || {{ template: 'plotly' }}, {{ responsive: true }});
                        }} else if (retries < maxRetries) {{
                            retries++; setTimeout(run, 100); 
                        }}
                    }};
                    run();
                """
            },

            # --- 8. BIOLOGIE (3DMOL) ---
            "bio": {
                "scripts": ["https://cdn.jsdelivr.net/npm/jquery@3.7.1/dist/jquery.min.js", "https://cdn.jsdelivr.net/npm/3dmol@2.4.2/build/3Dmol-min.js"],
                "container": f'<div id="visual-payload" style="display:none;">{payload}</div><div id="visual-target" style="width:100%; height:600px; position:relative; background:#ffffff; border:1px solid #e2e8f0; border-radius:8px; display:flex; align-items:center; justify-content:center; color:#64748b; font-size:12px;">Chargement du modèle moléculaire...</div>',
                "init": f"""
                    disableAutoResize = true; 
                    let retries = 0;
                    const maxRetries = {max_retries};
                    const run = () => {{
                        const target = document.getElementById('visual-target');
                        if (typeof $3Dmol !== 'undefined' && typeof jQuery !== 'undefined') {{
                            const b64 = document.getElementById('visual-payload').textContent.trim();
                            const clearBioLoading = () => target.removeAttribute('data-echo-visual-loading');
                            const bioTimeout = setTimeout(() => {{
                                if (target.getAttribute('data-echo-visual-loading') === '1') {{
                                    clearBioLoading();
                                    console.error("3Dmol Error: Download timeout");
                                    target.innerHTML = "⚠️ Délai dépassé lors du chargement moléculaire (RCSB/PubChem).";
                                }}
                            }}, 8000);
                            try {{
                                const rawData = new TextDecoder('utf-8').decode(Uint8Array.from(atob(b64), c => c.charCodeAt(0))).trim();
                                target.setAttribute('data-echo-visual-loading', '1');
                                target.innerHTML = '';
                                const viewer = $3Dmol.createViewer(target, {{ backgroundColor: 'white' }});
                                const applyBioStyleAndRender = (mdl) => {{
                                    const atoms = (mdl && typeof mdl.selectedAtoms === 'function') ? mdl.selectedAtoms({{}}) : [];
                                    if (!atoms || atoms.length === 0) {{
                                        throw new Error("Aucun atome valide extrait du payload moléculaire (utilisez un code RCSB PDB de 4 caractères comme 1BNA ou CID:<id>).");
                                    }}
                                    if (mdl && !mdl.modelData) {{
                                        mdl.modelData = {{ symmetries: [] }};
                                    }}
                                    viewer.setStyle({{}}, {{ cartoon: {{ color: 'spectrum' }}, stick: {{ radius: 0.15 }} }});
                                    viewer.zoomTo();
                                    viewer.render();
                                    clearTimeout(bioTimeout);
                                    clearBioLoading();
                                    disableAutoResize = false;
                                    if (typeof reportHeight === 'function') reportHeight();
                                }};

                                const cidMatch = rawData.match(/^(?:cid\\s*:\\s*)(\\d+)$/i);
                                const hasAtomLines = /^(ATOM\\s+|HETATM)/m.test(rawData);
                                const pdbMatch = (!hasAtomLines && rawData.length <= 160)
                                    ? (rawData.replace(/^PDB\\s*:\\s*/i, '').trim().match(/^([1-9][a-z0-9]{{3}})\\b/i) || rawData.match(/\\b([1-9][a-z0-9]{{3}})\\b/i))
                                    : null;

                                if (cidMatch) {{
                                    $3Dmol.download("cid:" + cidMatch[1], viewer, {{}}, (mdl) => {{
                                        try {{ applyBioStyleAndRender(mdl); }} catch (err) {{
                                            clearTimeout(bioTimeout);
                                            clearBioLoading();
                                            console.error("3Dmol CID Error:", err);
                                            target.innerHTML = "⚠️ Erreur de rendu 3Dmol : " + err.message;
                                        }}
                                    }});
                                }} else if (pdbMatch) {{
                                    const pdbId = pdbMatch[1].toUpperCase();
                                    $3Dmol.download("pdb:" + pdbId, viewer, {{ format: 'pdb' }}, (mdl) => {{
                                        try {{ applyBioStyleAndRender(mdl); }} catch (err) {{
                                            clearTimeout(bioTimeout);
                                            clearBioLoading();
                                            console.error("3Dmol PDB Error:", err);
                                            target.innerHTML = "⚠️ Erreur de rendu 3Dmol : " + err.message;
                                        }}
                                    }});
                                }} else {{
                                    const fmt = rawData.includes('_atom_site') ? 'cif' : (rawData.includes('V2000') || rawData.includes('V3000') ? 'sdf' : 'pdb');
                                    const mdl = viewer.addModel(rawData, fmt);
                                    applyBioStyleAndRender(mdl);
                                }}
                            }} catch(e) {{
                                clearTimeout(bioTimeout);
                                clearBioLoading();
                                console.error("3Dmol Error:", e);
                                target.innerHTML = "⚠️ Erreur de rendu 3Dmol : " + e.message;
                            }}
                        }} else if (retries < maxRetries) {{
                            retries++; setTimeout(run, 100); 
                        }} else {{
                            console.error("3Dmol Error: CDN Timeout");
                            target.innerHTML = "⚠️ Échec du chargement des librairies 3Dmol (CDN Timeout).";
                        }}
                    }};
                    run();
                """
            },

            # --- 9. DIRECT SVG ---
            "svg": {
                "scripts": [],
                "container": f'<div id="visual-payload" style="display:none;">{payload}</div><div id="visual-target" style="width:100%; min-height:400px; display:flex; align-items:center; justify-content:center; background:#ffffff; color:#64748b; font-size:12px;">Chargement du SVG...</div>',
                "init": f"""
                    let retries = 0;
                    const maxRetries = {max_retries};
                    const run = () => {{
                        const target = document.getElementById('visual-target');
                        if (!target && retries < maxRetries) {{
                            retries++; setTimeout(run, 100); return;
                        }}
                        
                        try {{
                            const b64 = document.getElementById('visual-payload').textContent.trim();
                            const rawData = new TextDecoder('utf-8').decode(Uint8Array.from(atob(b64), c => c.charCodeAt(0))).trim();
                            
                            if (rawData.toLowerCase().includes('<svg')) {{
                                // Extraction propre si le modèle a ajouté du texte autour
                                const svgMatch = rawData.match(/<svg[\\s\\S]*<\\/svg>/i);
                                target.innerHTML = svgMatch ? svgMatch[0] : rawData;
                                const svgEl = target.querySelector('svg');
                                if (svgEl) {{
                                    svgEl.style.maxWidth = '100%';
                                    svgEl.style.height = 'auto';
                                    svgEl.style.display = 'block';
                                    if (!svgEl.getAttribute('preserveAspectRatio')) {{
                                        svgEl.setAttribute('preserveAspectRatio', 'xMidYMid meet');
                                    }}
                                }}
                            }} else {{
                                const parser = new DOMParser();
                                const doc = parser.parseFromString(rawData, "image/svg+xml");
                                const svgEl = doc.querySelector('svg');
                                if (svgEl && !doc.querySelector('parsererror')) {{
                                    target.innerHTML = '';
                                    target.appendChild(svgEl);
                                    svgEl.style.maxWidth = '100%';
                                    svgEl.style.height = 'auto';
                                }} else {{
                                    console.error("SVG Render Error: Code SVG mal formé ou non détecté.");
                                    target.innerHTML = "⚠️ Code SVG mal formé ou non détecté.";
                                }}
                            }}
                            if (typeof reportHeight === 'function') reportHeight();
                        }} catch(e) {{
                            console.error("SVG Render Error:", e);
                            target.innerHTML = "⚠️ Erreur SVG : " + e.message;
                        }}
                    }};
                    run();
                """
            },

            # --- 10. WIDGET HTML INTERACTIF (HTML) ---
            "html": {
                "scripts": [],
                "csp": "default-src 'none'; script-src 'unsafe-inline' https://cdn.jsdelivr.net/npm/html-to-image@1.11.11/dist/html-to-image.js; style-src 'unsafe-inline'; img-src data: blob:; font-src data:; connect-src 'none';",
                "container": f'<div id="visual-payload" style="display:none;">{payload}</div><div id="visual-target" style="width:100%; min-height:360px; background:var(--echo-bg); color:var(--echo-text); overflow:auto; box-sizing:border-box;">Chargement du rendu interactif...</div>',
                "init": f"""
                    let retries = 0;
                    const maxRetries = {max_retries};
                    const run = () => {{
                        const target = document.getElementById('visual-target');
                        if (!target) {{
                            if (retries < maxRetries) {{
                                retries++;
                                setTimeout(run, 100);
                            }}
                            return;
                        }}
                        const payloadEl = document.getElementById('visual-payload');
                        if (!payloadEl) {{
                            if (retries < maxRetries) {{
                                retries++;
                                setTimeout(run, 100);
                            }}
                            return;
                        }}
                        try {{
                            const b64 = payloadEl.textContent.trim();
                            const rawData = new TextDecoder('utf-8').decode(Uint8Array.from(atob(b64), c => c.charCodeAt(0)));
                            const isFullDoc = /<!doctype|<html/i.test(rawData);
                            let headStyles = [];
                            let sourceRoot;

                            if (isFullDoc) {{
                                const doc = new DOMParser().parseFromString(rawData, 'text/html');
                                headStyles = doc.head ? Array.from(doc.head.querySelectorAll('style')) : [];
                                sourceRoot = doc.body || document.createElement('div');
                            }} else {{
                                const tmp = document.createElement('div');
                                tmp.innerHTML = rawData;
                                sourceRoot = tmp;
                            }}

                            const extractedScripts = [];
                            Array.from(sourceRoot.querySelectorAll('script')).forEach((sc) => {{
                                extractedScripts.push({{
                                    src: sc.getAttribute('src'),
                                    text: sc.textContent || ''
                                }});
                                if (sc.parentNode) sc.parentNode.removeChild(sc);
                            }});

                            target.innerHTML = '';
                            const root = document.createElement('div');
                            root.className = 'echo-html-root';
                            root.style.cssText = 'width:100%; box-sizing:border-box;';

                            headStyles.forEach((st) => {{
                                root.appendChild(document.importNode(st, true));
                            }});

                            while (sourceRoot.firstChild) {{
                                const child = sourceRoot.firstChild;
                                sourceRoot.removeChild(child);
                                root.appendChild(document.adoptNode ? document.adoptNode(child) : child);
                            }}
                            target.appendChild(root);

                            extractedScripts.forEach((sc) => {{
                                if (sc.src !== null) {{
                                    console.error("External script blocked by ECHO html engine: " + sc.src);
                                    return;
                                }}
                                if (sc.text && sc.text.trim().length > 0) {{
                                    const s = document.createElement('script');
                                    s.textContent = "try {{\\n(function() {{\\n" + sc.text + "\\n}})();\\n}} catch (e) {{\\nconsole.error('HTML Widget Error:', e);\\n}}";
                                    target.appendChild(s);
                                }}
                            }});

                            if (typeof reportHeight === 'function') reportHeight();
                            requestAnimationFrame(() => {{
                                if (typeof reportHeight === 'function') reportHeight();
                            }});
                            setTimeout(() => {{
                                if (typeof reportHeight === 'function') reportHeight();
                            }}, 150);
                        }} catch (e) {{
                            console.error("HTML Render Error:", e);
                            target.innerHTML = "⚠️ Erreur HTML : " + (e && e.message ? e.message : String(e));
                        }}
                    }};
                    run();
                """
            }
        }
        
        if moteur == "leaflet":
            moteur = "map"
        return configs.get(moteur, configs["mermaid"])
