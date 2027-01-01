<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { onDestroy } from 'svelte';
	import { toast } from 'svelte-sonner';
	import i18n from '$lib/i18n';
	import { chatId as activeChatIdStore } from '$lib/stores';
	import { requestEchoTabOpen } from '$lib/stores/echo';
	import { ECHO_IFRAME_SANDBOX } from '$lib/constants';
	import { getEchoToken, sendToEchoCodexMain } from '$lib/apis/echo';
	import {
		fetchEchoEmbedAsset,
		fetchEchoEmbedHtml,
		isValidEmbedAsset,
		isValidEmbedId
	} from '$lib/apis/embeds';
	import { injectCsp } from '$lib/utils/csp';
	import {
		isAllowedExternalMapUrl,
		registerEmbedWindow,
		unregisterEmbedWindow
	} from '$lib/utils/embedWindows';

	let {
		src = null,
		title = 'ECHO Embed',
		chatId = '',
		payload = null,
		csp = '',
		initialHeight = 320,
		className = 'w-full rounded-lg border border-gray-200 bg-white dark:border-gray-800 dark:bg-gray-950'
	}: {
		src?: string | null;
		title?: string;
		chatId?: string;
		payload?: unknown;
		csp?: string;
		initialHeight?: number;
		className?: string;
	} = $props();

	const ALPINE_DIRECTIVES = [
		'x-data',
		'x-init',
		'x-show',
		'x-bind',
		'x-on:',
		'x-model',
		'x-text',
		'x-html',
		'x-for',
		'x-if',
		'@click'
	];
	const CHARTJS_DIRECTIVES = ['new Chart(', 'Chart.'];
	const ALLOWED_CODEX_EXT_RE = /\.(png|svg|html|json|md|txt)$/i;
	const DEFAULT_SANDBOX_CSP =
		"default-src 'none'; script-src 'unsafe-inline' 'unsafe-eval' blob:; style-src 'unsafe-inline' blob: https: data:; img-src data: blob: https:; font-src data: https:; connect-src blob: data:;";

	let iframeEl: HTMLIFrameElement | null = $state(null);
	let renderedSrcdoc = $state('');
	let resolvedSrcUrl = $state<string | undefined>(undefined);
	let activeEmbedChatId = $state('');
	let loadError = $state('');
	let savingToCodex = $state(false);
	let registeredWin: Window | null = null;
	let blobUrls: string[] = [];
	let loadSeq = 0;

	function revokeBlobUrls(): void {
		for (const url of blobUrls) {
			try {
				URL.revokeObjectURL(url);
			} catch {
				// Ignorer les URLs déjà libérées
			}
		}
		blobUrls = [];
	}

	function rewriteAssetOrigin(doc: string): string {
		if (!doc || !doc.includes('__ECHO_ASSETS_ORIGIN__/echo/v1/assets/')) return doc;
		const origin = typeof window !== 'undefined' ? window.location.origin : '';
		return origin
			? doc.replaceAll('__ECHO_ASSETS_ORIGIN__/echo/v1/assets/', `${origin}/echo/v1/assets/`)
			: doc;
	}

	function makeScriptBlobTag(code: string, defer = false): string {
		const blob = new Blob([code], { type: 'text/javascript' });
		const url = URL.createObjectURL(blob);
		blobUrls.push(url);
		return `<script src="${url}"${defer ? ' defer' : ''}><\/script>`;
	}

	async function injectEmbeddedLibraries(html: string): Promise<string> {
		const scriptTags: string[] = [];

		if (ALPINE_DIRECTIVES.some((dir) => html.includes(dir))) {
			try {
				const { default: alpineCode } = await import('alpinejs/dist/cdn.min.js?raw');
				scriptTags.push(makeScriptBlobTag(alpineCode, true));
			} catch {
				// Librairie optionnelle : ne bloque pas le rendu
			}
		}

		if (CHARTJS_DIRECTIVES.some((dir) => html.includes(dir))) {
			try {
				const { default: chartCode } = await import('chart.js/dist/chart.umd.min.js?raw');
				scriptTags.push(makeScriptBlobTag(chartCode, false));
			} catch {
				// Librairie optionnelle : ne bloque pas le rendu
			}
		}

		if (scriptTags.length === 0) return html;
		const bundle = scriptTags.join('\n');
		if (/<\/head>/i.test(html)) {
			return html.replace(/<\/head>/i, `${bundle}\n</head>`);
		}
		return `${bundle}\n${html}`;
	}

	function buildAutoResizeScript(): string {
		return `<script>(function(){function s(){var h=Math.max(document.documentElement.scrollHeight||0,document.body?document.body.scrollHeight:0);parent.postMessage({type:'iframe:height',height:h},'*');}window.addEventListener('load',s);if(typeof ResizeObserver!=='undefined'){new ResizeObserver(s).observe(document.documentElement);}setTimeout(s,120);})();<\/script>`;
	}

	async function prepareHtmlDocument(rawHtml: string): Promise<string> {
		const rewritten = rewriteAssetOrigin(rawHtml);
		const withLibs = await injectEmbeddedLibraries(rewritten);
		const withResize = /<\/body>/i.test(withLibs)
			? withLibs.replace(/<\/body>/i, `${buildAutoResizeScript()}</body>`)
			: `${withLibs}${buildAutoResizeScript()}`;
		return injectCsp(withResize, csp || DEFAULT_SANDBOX_CSP);
	}

	async function handleFetchAsset(data: { reqId?: unknown; asset?: unknown; chatId?: unknown }) {
		const reqId = data?.reqId ?? null;
		const asset = typeof data?.asset === 'string' ? data.asset.trim() : '';
		const cid =
			(typeof data?.chatId === 'string' && data.chatId.trim()) ||
			activeEmbedChatId ||
			chatId ||
			$activeChatIdStore ||
			'';

		if (!isValidEmbedAsset(asset) || !cid) {
			iframeEl?.contentWindow?.postMessage({ type: 'echo:asset-error', reqId }, '*');
			return;
		}
		try {
			const blob = await fetchEchoEmbedAsset(getEchoToken(), cid, asset);
			iframeEl?.contentWindow?.postMessage({ type: 'echo:asset-blob', reqId, blob }, '*');
		} catch {
			iframeEl?.contentWindow?.postMessage({ type: 'echo:asset-error', reqId }, '*');
		}
	}

	async function handleSaveToCodex(data: {
		reqId?: unknown;
		filename?: unknown;
		mimeType?: unknown;
		dataUrl?: unknown;
		blob?: unknown;
		error?: unknown;
	}) {
		const reqId = data?.reqId ?? null;
		if (typeof data?.error === 'string' && data.error.trim()) {
			toast.error(data.error.trim());
			iframeEl?.contentWindow?.postMessage(
				{ type: 'echo:codex-error', reqId, reason: 'render_error' },
				'*'
			);
			return;
		}
		if (savingToCodex) {
			iframeEl?.contentWindow?.postMessage({ type: 'echo:codex-error', reqId, reason: 'busy' }, '*');
			return;
		}
		const cid = activeEmbedChatId || chatId || $activeChatIdStore || '';
		const rawName = typeof data?.filename === 'string' ? data.filename.trim() : '';
		const cleanName = rawName
			.replace(/^.*[\\/]/, '')
			.replace(/[^A-Za-z0-9._-]/g, '_')
			.slice(0, 120);
		const baseName = ALLOWED_CODEX_EXT_RE.test(cleanName) ? cleanName : 'schema.png';

		savingToCodex = true;
		try {
			const { path: savedPath } = await sendToEchoCodexMain({
				chatId: cid,
				baseName,
				dataUrl: typeof data?.dataUrl === 'string' ? data.dataUrl : undefined,
				blob: data?.blob instanceof Blob ? data.blob : undefined,
				mimeType: typeof data?.mimeType === 'string' ? data.mimeType : undefined
			});
			requestEchoTabOpen(cid, 'echo-codex', { workspace: 'main', file: savedPath });
			toast.success($i18n.t('echo.codeblock.sent_to_codex'));
			iframeEl?.contentWindow?.postMessage({ type: 'echo:codex-saved', reqId, path: savedPath }, '*');
		} catch (err) {
			const msg =
				err instanceof Error ? err.message : $i18n.t('echo.codeblock.send_to_codex_error');
			toast.error(msg);
			iframeEl?.contentWindow?.postMessage({ type: 'echo:codex-error', reqId }, '*');
		} finally {
			savingToCodex = false;
		}
	}

	function handleOpenExternalUrl(data: { url?: unknown }) {
		const rawUrl = typeof data?.url === 'string' ? data.url.trim() : '';
		if (!isAllowedExternalMapUrl(rawUrl)) return;
		if (typeof window !== 'undefined') {
			window.open(rawUrl, '_blank', 'noopener,noreferrer');
		}
	}

	function handleMessage(e: MessageEvent) {
		if (!iframeEl || e.source !== iframeEl.contentWindow) return;
		const data = (e.data ?? {}) as Record<string, unknown>;

		if (data.type === 'iframe:height' && typeof data.height === 'number' && Number.isFinite(data.height)) {
			iframeEl.style.height = `${Math.max(40, Math.min(data.height, 8000))}px`;
		} else if (data.type === 'pong') {
			iframeEl.contentWindow?.postMessage({ type: 'pong:ack' }, '*');
		} else if (data.type === 'payload') {
			iframeEl.contentWindow?.postMessage(
				{ type: 'payload', requestId: data.requestId ?? null, payload },
				'*'
			);
		} else if (data.type === 'echo:fetch-asset') {
			void handleFetchAsset(data);
		} else if (data.type === 'echo:save-to-codex') {
			void handleSaveToCodex(data);
		} else if (data.type === 'echo:open-external-url') {
			handleOpenExternalUrl(data);
		}
	}

	$effect(() => {
		const currentSrc = src;
		const fallbackChatId = chatId || $activeChatIdStore || '';
		const seq = ++loadSeq;
		loadError = '';

		if (!currentSrc) {
			revokeBlobUrls();
			renderedSrcdoc = '';
			resolvedSrcUrl = undefined;
			activeEmbedChatId = fallbackChatId;
			return;
		}

		if (currentSrc.startsWith('echo-embed://')) {
			const rawRest = currentSrc.slice('echo-embed://'.length);
			const qIdx = rawRest.indexOf('?');
			const embedId = (qIdx >= 0 ? rawRest.slice(0, qIdx) : rawRest).replace(/\/+$/, '');
			const params = qIdx >= 0 ? new URLSearchParams(rawRest.slice(qIdx + 1)) : null;
			const targetChatId = params?.get('chat_id')?.trim() || fallbackChatId;
			activeEmbedChatId = targetChatId;

			if (!isValidEmbedId(embedId) || !targetChatId) {
				loadError = $i18n.t('echo.embed.invalid_id', { defaultValue: 'Identifiant embed invalide' });
				renderedSrcdoc = '';
				resolvedSrcUrl = undefined;
				return;
			}

			void (async () => {
				try {
					const html = await fetchEchoEmbedHtml(getEchoToken(), targetChatId, embedId);
					if (seq !== loadSeq) return;
					revokeBlobUrls();
					renderedSrcdoc = await prepareHtmlDocument(html);
					resolvedSrcUrl = undefined;
				} catch (err) {
					if (seq !== loadSeq) return;
					loadError =
						err instanceof Error
							? err.message
							: $i18n.t('echo.embed.load_error', { defaultValue: 'Chargement embed impossible' });
					renderedSrcdoc = '';
				}
			})();
			return;
		}

		activeEmbedChatId = fallbackChatId;
		if (/^https?:\/\//i.test(currentSrc) || currentSrc.startsWith('/')) {
			revokeBlobUrls();
			renderedSrcdoc = '';
			resolvedSrcUrl = currentSrc;
			return;
		}

		void (async () => {
			revokeBlobUrls();
			const prepared = await prepareHtmlDocument(currentSrc);
			if (seq !== loadSeq) return;
			renderedSrcdoc = prepared;
			resolvedSrcUrl = undefined;
		})();
	});

	$effect(() => {
		const win = iframeEl?.contentWindow ?? null;
		if (registeredWin && registeredWin !== win) {
			unregisterEmbedWindow(registeredWin);
			registeredWin = null;
		}
		if (win && win !== registeredWin) {
			registerEmbedWindow(win);
			registeredWin = win;
		}
	});

	onDestroy(() => {
		if (registeredWin) {
			unregisterEmbedWindow(registeredWin);
			registeredWin = null;
		}
		revokeBlobUrls();
	});
</script>

<svelte:window onmessage={handleMessage} />

{#if loadError}
	<div class="rounded-lg border border-red-300 bg-red-50 px-3 py-2 text-xs text-red-700 dark:border-red-900 dark:bg-red-950/40 dark:text-red-300">
		{loadError}
	</div>
{:else}
	<iframe
		bind:this={iframeEl}
		{title}
		sandbox={ECHO_IFRAME_SANDBOX}
		src={resolvedSrcUrl}
		srcdoc={renderedSrcdoc || undefined}
		referrerpolicy="no-referrer"
		style="height: {initialHeight}px"
		class={className}
		onload={() => {
			if (iframeEl?.contentWindow && iframeEl.contentWindow !== registeredWin) {
				if (registeredWin) unregisterEmbedWindow(registeredWin);
				registerEmbedWindow(iframeEl.contentWindow);
				registeredWin = iframeEl.contentWindow;
			}
		}}
	></iframe>
{/if}
