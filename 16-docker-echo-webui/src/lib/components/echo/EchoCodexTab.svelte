<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 -->
<script lang="ts">
	import { getContext, onDestroy, onMount, tick } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as i18nType } from 'i18next';
	import { toast } from 'svelte-sonner';
	import EchoSpinner from '$lib/components/echo/ui/EchoSpinner.svelte';
	import EchoConfirmDialog from '$lib/components/echo/ui/EchoConfirmDialog.svelte';
	import { echoHostComponents } from '$lib/stores/echo/hostComponents';
	import {
		getEchoToken,
		getEchoCodexChats,
		getEchoCodexTree,
		getEchoCodexFile,
		getEchoCodexOfficePreview,
		saveEchoCodexFile,
		deleteEchoCodexFile,
		getEchoCodexLog,
		downloadEchoCodexFileBlob,
		createEchoCodexExportTicket,
		buildEchoCodexExportDownloadUrl,
		mkdirEchoCodex,
		renameEchoCodex,
		restoreEchoCodexFile,
		uploadEchoCodexFile,
		aiEditEchoCodexFile,
		type EchoCodexChatEntry,
		type EchoCodexAiEditPayload,
		type EchoCodexVersionEntry
	} from '$lib/apis/echo';
	import { ECHO_COGNITIVE_MODELS, echoCodexTarget, echoCodexDetachedFile } from '$lib/stores/echo';
	import EchoCodexEditor from './EchoCodexEditor.svelte';
	import {
		SELECTABLE_CODEX_LANGUAGES,
		detectCodexLanguage,
		getCanonicalExtForLanguage,
		getCodexLanguageSpec,
		isConvertibleOfficeFile
	} from './codexLanguages';

	export let chatId: string = '';

	const i18n: Writable<i18nType> = getContext('i18n');

	let currentChatId = '';
	let crossReadChatId = '';
	let currentChatTitle = $i18n.t('echo.codex.current_chat');
	let otherChats: EchoCodexChatEntry[] = [];
	let workspaces = [
		{ id: 'main', label: 'Main', writable: true, versioned: true },
		{ id: 'sandbox', label: 'Sandbox', writable: true, versioned: false },
		{ id: 'plans', label: 'Plans', writable: false, versioned: true },
		{ id: 'generated', label: 'Generated', writable: false, versioned: true },
		{ id: 'files', label: 'Files', writable: false, versioned: false }
	];

	let selectedWorkspace = 'main';
	let currentDirPath = '';
	let selectedPath = '';
	let fileContent = '';
	let savedFileContent = '';
	let fileMeta: {
		is_binary?: boolean;
		mime?: string;
		size_bytes?: number;
		hex_preview?: string;
		language?: string;
		total_lines?: number;
		display_name?: string;
		file_id?: string;
	} | null = null;
	let viewMode: 'code' | 'preview' = 'code';
	let previewBlobUrl = '';
	let officePreviewMarkdown = '';
	let officePreviewLoading = false;
	let officePreviewError = '';
	let officePreviewTruncated = false;
	let officePreviewLoadedKey = '';

	let codexEditorRef: EchoCodexEditor | null = null;
	let editorSelection = '';
	let manualLanguageOverride = '';
	let editorWordWrap = true;
	let cursorInfo = { line: 1, col: 1, lineCount: 0, selectionChars: 0, selectionLines: 0 };
	let aiInstruction = '';
	let aiModel = 'MODEL_APOLLO';
	let isAiEditing = false;
	let aiPendingContent: string | null = null;
	let aiLastInstruction = '';
	let aiUsedModel = '';
	let aiDiffViewMode: 'diff' | 'full' = 'diff';

	const AI_MODELS = [
		ECHO_COGNITIVE_MODELS.MODEL_APOLLO,
		ECHO_COGNITIVE_MODELS.MODEL_PROMETHEUS,
		ECHO_COGNITIVE_MODELS.MODEL_ATHENA,
		ECHO_COGNITIVE_MODELS.MODEL_ZEPHYR
	].map((m) => ({ id: m.key, label: m.label, labelKey: m.labelKey }));

	type QuickActionId = NonNullable<EchoCodexAiEditPayload['quick_action']>;
	const QUICK_ACTIONS: Array<{ id: QuickActionId; icon: string; labelKey: string }> = [
		{ id: 'shorter', icon: '✂️', labelKey: 'echo.codex.qa_shorter' },
		{ id: 'longer', icon: '📝', labelKey: 'echo.codex.qa_longer' },
		{ id: 'comment', icon: '💬', labelKey: 'echo.codex.qa_comment' },
		{ id: 'uncomment', icon: '🧹', labelKey: 'echo.codex.qa_uncomment' },
		{ id: 'refactor', icon: '♻️', labelKey: 'echo.codex.qa_refactor' },
		{ id: 'fix', icon: '🐛', labelKey: 'echo.codex.qa_fix' },
		{ id: 'tests', icon: '🧪', labelKey: 'echo.codex.qa_tests' },
		{ id: 'optimize', icon: '⚡', labelKey: 'echo.codex.qa_optimize' }
	];

	let commitMessage = '';
	let versions: EchoCodexVersionEntry[] = [];
	let versionIdx = -1;
	let viewingCommit = '';

	let treeEntries: any[] = [];

	let loadingTree = false;
	let loadingFile = false;
	let isSaving = false;
	let isDeleting = false;
	let isMutating = false;
	let isUploading = false;
	let isDraggingOver = false;

	let splitWidth = 0;
	let showTreePanel = true;
	let userTreeWidth: number | null = null;
	let resizingTree = false;
	let resizeStartX = 0;
	let resizeStartWidth = 240;
	let fileUploadInput: HTMLInputElement | null = null;
	let previewLoadSeq = 0;

	let renamingEntryPath = '';
	let renamingDraftName = '';
	let renameInputRef: HTMLInputElement | null = null;
	let isSubmittingRename = false;

	let editorViewportRef: HTMLDivElement | null = null;
	let previewContainerRef: HTMLDivElement | null = null;
	let pdfIframeRef: HTMLIFrameElement | null = null;
	let htmlIframeRef: HTMLIFrameElement | null = null;
	let activePrintIframe: HTMLIFrameElement | null = null;
	let domSelectionText = '';
	let copySuccess = false;
	let copySuccessTimer: ReturnType<typeof setTimeout> | null = null;

	const EXPORTABLE_CODEX_WORKSPACES = new Set(['main', 'sandbox', 'generated']);
	let isExportingWorkspace = false;

	const getEffectiveChatId = () => crossReadChatId || chatId;
	$: effectiveChatId = crossReadChatId || chatId;
	$: canExportWorkspace = EXPORTABLE_CODEX_WORKSPACES.has(selectedWorkspace);
	$: isCrossRead = Boolean(crossReadChatId && crossReadChatId !== chatId);
	$: crossReadChatTitle = isCrossRead
		? otherChats.find((c) => c.id === crossReadChatId)?.title ||
			$i18n.t('echo.codex.chat_short', { id: crossReadChatId.slice(0, 8) })
		: '';
	$: currentWsObj = workspaces.find((w) => w.id === selectedWorkspace) || workspaces[0];
	$: isWritable = currentWsObj.writable && !isCrossRead;
	$: isHistoryMode = Boolean(viewingCommit);
	$: canEdit = isWritable && !isHistoryMode;
	$: activeCommitSha = viewingCommit || undefined;
	$: activeVersionEntry =
		versionIdx >= 0 && versionIdx < versions.length ? versions[versionIdx] : null;
	$: isDeletable = !isCrossRead;
	$: canDeleteEntry = (isDir: boolean): boolean =>
		isDeletable && !(isDir && (selectedWorkspace === 'plans' || selectedWorkspace === 'files'));
	$: isDirty = Boolean(
		selectedPath && canEdit && !fileMeta?.is_binary && fileContent !== savedFileContent
	);
	$: detectedLanguage = selectedPath
		? detectCodexLanguage({
				path: selectedDisplayName || selectedPath,
				backendLang: fileMeta?.language || null,
				mime: fileMeta?.mime || null,
				isBinary: fileMeta?.is_binary,
				content: fileMeta?.is_binary ? null : fileContent
			})
		: 'plaintext';
	$: activeLanguage = manualLanguageOverride || detectedLanguage;
	$: activeLangSpec = getCodexLanguageSpec(activeLanguage);
	$: isEditableTextLanguage = Boolean(
		selectedPath &&
			!fileMeta?.is_binary &&
			(activeLangSpec.category === 'code' ||
				(activeLangSpec.category === 'document' &&
					!['pdf', 'docx', 'xlsx', 'pptx'].includes(activeLangSpec.id)))
	);

	const resetEditorLanguageState = () => {
		manualLanguageOverride = '';
		cursorInfo = { line: 1, col: 1, lineCount: 0, selectionChars: 0, selectionLines: 0 };
	};

	const resetAiState = () => {
		editorSelection = '';
		domSelectionText = '';
		renamingEntryPath = '';
		renamingDraftName = '';
		copySuccess = false;
		aiPendingContent = null;
		aiLastInstruction = '';
		aiUsedModel = '';
		aiDiffViewMode = 'diff';
	};

	const resetVersionState = () => {
		versions = [];
		versionIdx = -1;
		viewingCommit = '';
	};

	const revokePreviewBlob = () => {
		if (previewBlobUrl) {
			try {
				URL.revokeObjectURL(previewBlobUrl);
			} catch {
				// ignore
			}
			previewBlobUrl = '';
		}
	};

	const resetOfficePreview = () => {
		++previewLoadSeq;
		officePreviewMarkdown = '';
		officePreviewLoading = false;
		officePreviewError = '';
		officePreviewTruncated = false;
		officePreviewLoadedKey = '';
	};

	onDestroy(() => {
		revokePreviewBlob();
		if (typeof document !== 'undefined') {
			document.removeEventListener('selectionchange', updateDomSelection);
		}
		if (copySuccessTimer) {
			clearTimeout(copySuccessTimer);
			copySuccessTimer = null;
		}
		if (activePrintIframe) {
			activePrintIframe.remove();
			activePrintIframe = null;
		}
	});

	$: if (chatId && chatId !== currentChatId) {
		currentChatId = chatId;
		crossReadChatId = '';
		currentChatTitle = $i18n.t('echo.codex.current_chat');
		otherChats = [];
		currentDirPath = '';
		selectedPath = '';
		fileContent = '';
		savedFileContent = '';
		fileMeta = null;
		viewMode = 'code';
		resetVersionState();
		aiInstruction = '';
		resetEditorLanguageState();
		resetAiState();
		revokePreviewBlob();
		resetOfficePreview();
		void loadChats();
		if ($echoCodexTarget?.chatId !== chatId) {
			void loadTree('');
		}
	}

	const getExt = (path: string): string => {
		const idx = path.lastIndexOf('.');
		return idx >= 0 ? path.slice(idx + 1).toLowerCase() : '';
	};

	const getEntryPath = (entry: any): string =>
		typeof entry === 'string'
			? entry.replace(/^\/+/, '')
			: String(entry?.path || entry?.filename || entry?.name || '').replace(/^\/+/, '');

	const getEntryName = (entry: any): string => {
		if (typeof entry === 'string') return entry.split('/').pop() || entry;
		const p = getEntryPath(entry);
		return String(entry?.name || (p ? p.split('/').pop() : '') || '');
	};

	const isDirEntry = (entry: any): boolean =>
		typeof entry === 'object' &&
		entry !== null &&
		['directory', 'dir', 'folder'].includes(String(entry?.type || '').toLowerCase());

	const getEntryShortId = (entry: any): string =>
		String(entry?.short_id || (entry?.file_id ? String(entry.file_id).slice(0, 8) : ''));

	const formatShortFileDate = (ts?: number): string => {
		if (!ts || !Number.isFinite(ts)) return '';
		try {
			return new Intl.DateTimeFormat(undefined, {
				day: '2-digit',
				month: '2-digit',
				hour: '2-digit',
				minute: '2-digit'
			}).format(new Date(ts * 1000));
		} catch {
			return '';
		}
	};

	$: duplicateFileNames = (() => {
		const counts = new Map<string, number>();
		if (selectedWorkspace !== 'files') return new Set<string>();
		for (const e of treeEntries) {
			if (isDirEntry(e)) continue;
			const key = getEntryName(e).toLowerCase();
			if (key) counts.set(key, (counts.get(key) || 0) + 1);
		}
		const dupes = new Set<string>();
		for (const [k, v] of counts.entries()) {
			if (v >= 2) dupes.add(k);
		}
		return dupes;
	})();

	$: selectedEntry = selectedPath
		? treeEntries.find((e) => getEntryPath(e) === selectedPath) ?? null
		: null;
	$: selectedDisplayName = selectedPath
		? selectedEntry
			? getEntryName(selectedEntry)
			: fileMeta?.display_name || selectedPath
		: '';
	$: selectedShortId =
		selectedWorkspace === 'files'
			? selectedEntry
				? getEntryShortId(selectedEntry)
				: fileMeta?.file_id
					? String(fileMeta.file_id).slice(0, 8)
					: ''
			: '';

	$: maxTreeWidth =
		splitWidth > 0 ? Math.max(200, Math.min(420, splitWidth - 260, Math.floor(splitWidth * 0.45))) : 420;
	$: autoTreeWidth = (() => {
		const maxChars = treeEntries.reduce((acc, entry) => Math.max(acc, getEntryName(entry).length), 14);
		return Math.max(200, Math.min(maxTreeWidth, Math.round(maxChars * 7.4 + (isWritable ? 112 : isDeletable ? 90 : 68))));
	})();
	$: effectiveTreeWidth = Math.max(180, Math.min(maxTreeWidth, userTreeWidth ?? autoTreeWidth));

	const startTreeResize = (event: PointerEvent) => {
		if (event.button !== 0) return;
		event.preventDefault();
		(event.currentTarget as HTMLElement)?.setPointerCapture?.(event.pointerId);
		resizingTree = true;
		resizeStartX = event.clientX;
		resizeStartWidth = effectiveTreeWidth;
	};

	const moveTreeResize = (event: PointerEvent) => {
		if (!resizingTree) return;
		userTreeWidth = Math.max(180, Math.min(maxTreeWidth, resizeStartWidth + event.clientX - resizeStartX));
	};

	const endTreeResize = () => {
		resizingTree = false;
	};

	const resetTreeResize = () => {
		userTreeWidth = null;
	};

	const handleResizerKeydown = (event: KeyboardEvent) => {
		if (event.key === 'Enter') {
			event.preventDefault();
			resetTreeResize();
			return;
		}
		if (['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) {
			event.preventDefault();
			const next =
				event.key === 'Home'
					? 180
					: event.key === 'End'
						? maxTreeWidth
						: effectiveTreeWidth + (event.key === 'ArrowRight' ? 16 : -16);
			userTreeWidth = Math.max(180, Math.min(maxTreeWidth, next));
		}
	};

	const parseCsvRows = (text: string, delimiter: string): string[][] => {
		const rows: string[][] = [];
		let row: string[] = [];
		let field = '';
		let inQuotes = false;
		for (let i = 0; i < text.length; i++) {
			const ch = text[i];
			if (inQuotes) {
				if (ch === '"') {
					if (text[i + 1] === '"') {
						field += '"';
						i++;
					} else {
						inQuotes = false;
					}
				} else {
					field += ch;
				}
			} else if (ch === '"') {
				inQuotes = true;
			} else if (ch === delimiter) {
				row.push(field);
				field = '';
			} else if (ch === '\n' || (ch === '\r' && text[i + 1] === '\n')) {
				if (ch === '\r') i++;
				row.push(field);
				field = '';
				if (row.some((c) => c !== '')) rows.push(row);
				row = [];
			} else {
				field += ch;
			}
		}
		row.push(field);
		if (row.some((c) => c !== '')) rows.push(row);
		return rows;
	};

	type PreviewKind =
		| 'image'
		| 'pdf'
		| 'office'
		| 'audio'
		| 'video'
		| 'markdown'
		| 'svg'
		| 'html'
		| 'csv'
		| 'none';

	const PREVIEW_BLOB_MIME_BY_EXT: Record<string, string> = {
		pdf: 'application/pdf',
		png: 'image/png',
		jpg: 'image/jpeg',
		jpeg: 'image/jpeg',
		gif: 'image/gif',
		webp: 'image/webp',
		bmp: 'image/bmp',
		ico: 'image/x-icon',
		avif: 'image/avif',
		mp3: 'audio/mpeg',
		wav: 'audio/wav',
		ogg: 'audio/ogg',
		m4a: 'audio/mp4',
		flac: 'audio/flac',
		aac: 'audio/aac',
		opus: 'audio/opus',
		weba: 'audio/webm',
		mp4: 'video/mp4',
		m4v: 'video/mp4',
		webm: 'video/webm',
		ogv: 'video/ogg',
		mov: 'video/quicktime'
	};

	const computePreviewCapabilities = (
		path: string,
		meta: { is_binary?: boolean; mime?: string } | null
	) => {
		const ext = getExt(path);
		const mime = String(meta?.mime || '').toLowerCase();
		const isBinary = Boolean(meta?.is_binary);

		const isSvg = !isBinary && (ext === 'svg' || mime === 'image/svg+xml');
		const isImage =
			!isSvg &&
			((mime.startsWith('image/') && mime !== 'image/svg+xml') ||
				['png', 'jpg', 'jpeg', 'gif', 'webp', 'bmp', 'ico', 'avif'].includes(ext));
		const isPdf = mime === 'application/pdf' || ext === 'pdf';
		const isOffice = isConvertibleOfficeFile(ext, mime);
		const isAudio =
			mime.startsWith('audio/') ||
			['mp3', 'wav', 'ogg', 'm4a', 'flac', 'aac', 'opus', 'weba'].includes(ext);
		const isVideo =
			mime.startsWith('video/') || ['mp4', 'webm', 'ogv', 'mov', 'm4v'].includes(ext);
		const isMarkdown = !isBinary && ['md', 'markdown', 'mkd'].includes(ext);
		const isHtml = !isBinary && ['html', 'htm'].includes(ext);
		const isCsv = !isBinary && ['csv', 'tsv'].includes(ext);

		let kind: PreviewKind = 'none';
		if (isSvg) kind = 'svg';
		else if (isImage) kind = 'image';
		else if (isPdf) kind = 'pdf';
		else if (isOffice) kind = 'office';
		else if (isAudio) kind = 'audio';
		else if (isVideo) kind = 'video';
		else if (isMarkdown) kind = 'markdown';
		else if (isHtml) kind = 'html';
		else if (isCsv) kind = 'csv';

		const needsBlob = isImage || isPdf || isAudio || isVideo;
		const canPreview = kind !== 'none';

		return {
			kind,
			needsBlob,
			canPreview,
			isImage,
			isPdf,
			isOffice,
			isAudio,
			isVideo,
			isMarkdown,
			isSvg,
			isHtml,
			isCsv
		};
	};

	$: fileExt = getExt(selectedDisplayName || selectedPath);
	$: previewCaps = computePreviewCapabilities(selectedDisplayName || selectedPath, fileMeta);
	$: canPreview = previewCaps.canPreview;
	$: csvRows = previewCaps.kind === 'csv' ? parseCsvRows(fileContent, fileExt === 'tsv' ? '\t' : ',') : [];

	const loadPreviewBlob = async (cid: string, ws: string, path: string, commit?: string) => {
		const seq = ++previewLoadSeq;
		revokePreviewBlob();
		const token = getEchoToken();
		if (!token || !cid || !path) return;
		try {
			const rawBlob = await downloadEchoCodexFileBlob(token, cid, ws, path, undefined, commit);
			if (seq !== previewLoadSeq) return;
			const rawType = (rawBlob.type || '').split(';')[0].trim().toLowerCase();
			const metaType = (fileMeta?.mime || '').split(';')[0].trim().toLowerCase();
			const extType = PREVIEW_BLOB_MIME_BY_EXT[getExt(path)] || '';
			const targetType =
				rawType && rawType !== 'application/octet-stream'
					? rawType
					: extType || (metaType && metaType !== 'application/octet-stream' ? metaType : rawType);
			const typedBlob =
				targetType && rawType !== targetType
					? new Blob([rawBlob], { type: targetType })
					: rawBlob;
			previewBlobUrl = URL.createObjectURL(typedBlob);
		} catch {
			// ignore
		}
	};

	const loadOfficePreview = async (cid: string, ws: string, path: string, commit?: string) => {
		const seq = ++previewLoadSeq;
		const token = getEchoToken();
		if (!token || !cid || !path) return;
		officePreviewLoading = true;
		officePreviewError = '';
		try {
			const res = await getEchoCodexOfficePreview(token, cid, ws, path, commit);
			if (seq !== previewLoadSeq) return;
			officePreviewMarkdown = res.markdown || '';
			officePreviewTruncated = Boolean(res.truncated);
			officePreviewLoadedKey = `${cid}:${ws}:${path}:${commit || ''}`;
		} catch (e: any) {
			if (seq !== previewLoadSeq) return;
			officePreviewError = e?.message || 'Error';
		} finally {
			if (seq === previewLoadSeq) {
				officePreviewLoading = false;
			}
		}
	};

	let treeLoadSeq = 0;
	let fileLoadSeq = 0;
	let chatsLoadSeq = 0;

	const loadChats = async () => {
		const token = getEchoToken();
		if (!token || !chatId) return;
		const seq = ++chatsLoadSeq;
		try {
			const res = await getEchoCodexChats(token, chatId);
			if (seq !== chatsLoadSeq) return;
			currentChatTitle = res?.current?.title || $i18n.t('echo.codex.current_chat');
			otherChats = Array.isArray(res?.others) ? res.others : [];
		} catch {
			// Non bloquant
		}
	};

	const loadTree = async (
		dirPath: string = currentDirPath,
		autoFallbackWorkspace: boolean = false
	) => {
		const token = getEchoToken();
		const targetCid = getEffectiveChatId();
		if (!token || !targetCid) return;
		const seq = ++treeLoadSeq;
		loadingTree = true;
		try {
			const res = await getEchoCodexTree(token, targetCid, selectedWorkspace, dirPath);
			if (seq !== treeLoadSeq) return;
			let entries = res?.entries || res || [];
			if (autoFallbackWorkspace && !dirPath && entries.length === 0) {
				for (const candidate of workspaces) {
					if (candidate.id === selectedWorkspace) continue;
					const candRes = await getEchoCodexTree(token, targetCid, candidate.id, '');
					if (seq !== treeLoadSeq) return;
					const candEntries = candRes?.entries || candRes || [];
					if (Array.isArray(candEntries) && candEntries.length > 0) {
						selectedWorkspace = candidate.id;
						entries = candEntries;
						break;
					}
				}
			}
			treeEntries = entries;
		} catch (e: any) {
			if (seq !== treeLoadSeq) return;
			toast.error($i18n.t('echo.codex.load_error', { message: e.message || '' }));
		} finally {
			if (seq === treeLoadSeq) {
				loadingTree = false;
			}
		}
	};

	const navigateToDir = async (dirPath: string) => {
		currentDirPath = dirPath;
		await loadTree(dirPath);
	};

	const applyLoadedFile = (
		path: string,
		res: any,
		preserveViewMode: boolean,
		forceCodeMode = false,
		commit?: string
	) => {
		const targetCid = getEffectiveChatId();
		resetOfficePreview();
		if (typeof res === 'string') {
			fileMeta = null;
			fileContent = res;
			savedFileContent = res;
			const caps = computePreviewCapabilities(path, null);
			if (!preserveViewMode) {
				viewMode = !forceCodeMode && caps.canPreview ? 'preview' : 'code';
			} else if (viewMode === 'preview' && !caps.canPreview) {
				viewMode = 'code';
			}
		} else {
			const nextMeta = {
				is_binary: Boolean(res?.is_binary),
				mime: res?.mime_type || res?.mime,
				size_bytes: res?.size_bytes,
				hex_preview: res?.hex_preview,
				language: res?.language,
				total_lines: res?.total_lines,
				display_name: res?.display_name,
				file_id: res?.file_id
			};
			fileMeta = nextMeta;
			fileContent = res?.content ?? '';
			savedFileContent = fileContent;
			const caps = computePreviewCapabilities(res?.display_name || path, nextMeta);
			if (!preserveViewMode) {
				viewMode = !forceCodeMode && caps.canPreview ? 'preview' : 'code';
			} else if (viewMode === 'preview' && !caps.canPreview) {
				viewMode = 'code';
			}
			if (viewMode === 'preview' && caps.needsBlob && targetCid) {
				void loadPreviewBlob(targetCid, selectedWorkspace, path, commit);
			}
			if (viewMode === 'preview' && caps.kind === 'office' && targetCid) {
				void loadOfficePreview(targetCid, selectedWorkspace, path, commit);
			}
		}
	};

	const selectFile = async (path: string, forceCodeMode = false, preserveExplorer = false) => {
		if (!path) return;
		const seq = ++fileLoadSeq;
		selectedPath = path;
		resetVersionState();
		viewMode = 'code';
		fileMeta = null;
		savedFileContent = '';
		resetEditorLanguageState();
		resetAiState();
		revokePreviewBlob();
		resetOfficePreview();
		if (!preserveExplorer && splitWidth > 0 && splitWidth < 480) {
			showTreePanel = false;
		}
		const token = getEchoToken();
		const targetCid = getEffectiveChatId();
		if (!token || !targetCid) return;

		const wsAtStart = selectedWorkspace;
		loadingFile = true;
		try {
			const res = await getEchoCodexFile(token, targetCid, wsAtStart, path);
			if (seq !== fileLoadSeq) return;
			applyLoadedFile(path, res, false, forceCodeMode);
			if (currentWsObj.versioned) {
				void (async () => {
					try {
						const logRes = await getEchoCodexLog(token, targetCid, wsAtStart, path, 100);
						if (seq !== fileLoadSeq) return;
						const rawLogs: EchoCodexVersionEntry[] =
							logRes?.logs || logRes?.commits || (Array.isArray(logRes) ? logRes : []);
						versions = [...rawLogs].reverse();
						versionIdx = versions.length - 1;
					} catch {
						// Non bloquant
					}
				})();
			}
		} catch (e: any) {
			if (seq !== fileLoadSeq) return;
			toast.error($i18n.t('echo.codex.read_file_error', { message: e.message || '' }));
		} finally {
			if (seq === fileLoadSeq) {
				loadingFile = false;
			}
		}
	};

	let promptInputRef: HTMLInputElement | null = null;
	let confirmDialog = {
		show: false,
		title: '',
		message: '',
		confirmLabel: '',
		input: false,
		inputValue: '',
		inputPlaceholder: '',
		onConfirm: null as null | ((inputValue: string) => Promise<void> | void)
	};
	const openConfirm = (opts: {
		title: string;
		message: string;
		confirmLabel: string;
		onConfirm: () => Promise<void> | void;
	}) => {
		confirmDialog = {
			show: true,
			input: false,
			inputValue: '',
			inputPlaceholder: '',
			...opts
		};
	};
	const openPrompt = (opts: {
		title: string;
		message: string;
		confirmLabel: string;
		inputValue?: string;
		inputPlaceholder?: string;
		onConfirm: (value: string) => Promise<void> | void;
	}) => {
		confirmDialog = {
			show: true,
			title: opts.title,
			message: opts.message,
			confirmLabel: opts.confirmLabel,
			input: true,
			inputValue: opts.inputValue ?? '',
			inputPlaceholder: opts.inputPlaceholder ?? '',
			onConfirm: opts.onConfirm
		};
		void tick().then(() => {
			if (!promptInputRef) return;
			promptInputRef.focus();
			const len = promptInputRef.value.length;
			promptInputRef.setSelectionRange(len, len);
		});
	};
	const runConfirmedAction = async () => {
		const action = confirmDialog.onConfirm;
		const value = confirmDialog.inputValue;
		confirmDialog.onConfirm = null;
		if (action) await action(value);
	};

	const executeLoadRevision = async (commitHash: string, targetIdx?: number) => {
		if (!selectedPath || !commitHash) return;
		const token = getEchoToken();
		const targetCid = getEffectiveChatId();
		if (!token || !targetCid) return;
		const seq = ++fileLoadSeq;
		const path = selectedPath;
		resetAiState();
		revokePreviewBlob();
		resetOfficePreview();
		loadingFile = true;
		try {
			const res = await getEchoCodexFile(token, targetCid, selectedWorkspace, path, commitHash);
			if (seq !== fileLoadSeq) return;
			viewingCommit = commitHash;
			if (typeof targetIdx === 'number') {
				versionIdx = targetIdx;
			} else {
				const foundIdx = versions.findIndex(
					(v) => v.hash_full === commitHash || v.hash_full.startsWith(commitHash) || v.hash === commitHash
				);
				versionIdx = foundIdx;
			}
			applyLoadedFile(path, res, true, false, commitHash);
		} catch (e: any) {
			if (seq !== fileLoadSeq) return;
			toast.error($i18n.t('echo.codex.load_revision_error', { message: e.message || '' }));
		} finally {
			if (seq === fileLoadSeq) {
				loadingFile = false;
			}
		}
	};

	const loadRevision = async (commitHash: string, targetIdx?: number) => {
		if (!selectedPath || !commitHash) return;
		if (isDirty && !isHistoryMode) {
			openConfirm({
				title: $i18n.t('echo.common.confirm'),
				message: $i18n.t('echo.codex.unsaved_changes_confirm'),
				confirmLabel: $i18n.t('echo.common.confirm'),
				onConfirm: () => executeLoadRevision(commitHash, targetIdx)
			});
			return;
		}
		await executeLoadRevision(commitHash, targetIdx);
	};

	const returnToPresent = () => {
		if (!selectedPath) return;
		void selectFile(selectedPath, viewMode === 'code');
	};

	const stepVersion = (delta: -1 | 1) => {
		if (!currentWsObj.versioned || versions.length === 0) return;
		const nextIdx = Math.max(0, Math.min(versions.length - 1, versionIdx + delta));
		if (nextIdx === versionIdx) return;
		if (nextIdx === versions.length - 1) {
			returnToPresent();
			return;
		}
		void loadRevision(versions[nextIdx].hash_full, nextIdx);
	};

	const handleToggleViewMode = (mode: 'code' | 'preview') => {
		viewMode = mode;
		domSelectionText = '';
		const targetCid = getEffectiveChatId();
		if (mode === 'preview' && previewCaps.needsBlob && !previewBlobUrl && selectedPath && targetCid) {
			void loadPreviewBlob(targetCid, selectedWorkspace, selectedPath, activeCommitSha);
		}
		if (
			mode === 'preview' &&
			previewCaps.kind === 'office' &&
			selectedPath &&
			targetCid &&
			officePreviewLoadedKey !==
				`${targetCid}:${selectedWorkspace}:${selectedPath}:${activeCommitSha || ''}` &&
			!officePreviewLoading
		) {
			void loadOfficePreview(targetCid, selectedWorkspace, selectedPath, activeCommitSha);
		}
	};

	const handleLanguageChange = async (newLang: string) => {
		manualLanguageOverride = newLang;
		if (!canEdit || !selectedPath) return;
		const newExt = getCanonicalExtForLanguage(newLang);
		if (!newExt) return;
		const lastSlash = selectedPath.lastIndexOf('/');
		const dir = lastSlash >= 0 ? selectedPath.slice(0, lastSlash + 1) : '';
		const base = lastSlash >= 0 ? selectedPath.slice(lastSlash + 1) : selectedPath;
		const dotIdx = base.lastIndexOf('.');
		const currentExt = dotIdx > 0 ? base.slice(dotIdx).toLowerCase() : '';
		if (currentExt === newExt.toLowerCase()) return;
		const stem = dotIdx > 0 ? base.slice(0, dotIdx) : base;
		const oldPath = selectedPath;
		const newPath = `${dir}${stem}${newExt}`;
		openConfirm({
			title: $i18n.t('echo.common.confirm'),
			message: $i18n.t('echo.codex.rename_confirm', { oldPath, newPath }),
			confirmLabel: $i18n.t('echo.common.confirm'),
			onConfirm: async () => {
				const token = getEchoToken();
				const targetCid = getEffectiveChatId();
				if (!token || !targetCid) return;
				isMutating = true;
				try {
					await renameEchoCodex(token, targetCid, selectedWorkspace, oldPath, newPath);
					selectedPath = newPath;
					manualLanguageOverride = '';
					toast.success($i18n.t('echo.codex.rename_success', { path: newPath }));
					await loadTree(currentDirPath);
				} catch (e: any) {
					toast.error($i18n.t('echo.codex.rename_error', { message: e.message || '' }));
				} finally {
					isMutating = false;
				}
			}
		});
	};

	const handleSave = async () => {
		if (!canEdit || !selectedPath) return;
		const token = localStorage?.token;
		const targetCid = getEffectiveChatId();
		if (!token || !targetCid) return;

		isSaving = true;
		try {
			await saveEchoCodexFile(token, targetCid, {
				workspace: selectedWorkspace,
				path: selectedPath,
				content: fileContent,
				message: commitMessage.trim() || `Update ${selectedPath} via Codex UI`
			});
			savedFileContent = fileContent;
			toast.success(
				currentWsObj.versioned
					? $i18n.t('echo.codex.save_commit_success')
					: $i18n.t('echo.codex.save_success')
			);
			commitMessage = '';
			await loadTree();
			if (currentWsObj.versioned) {
				try {
					const logRes = await getEchoCodexLog(
						token,
						targetCid,
						selectedWorkspace,
						selectedPath,
						100
					);
					const rawLogs: EchoCodexVersionEntry[] =
						logRes?.logs || logRes?.commits || (Array.isArray(logRes) ? logRes : []);
					versions = [...rawLogs].reverse();
					versionIdx = versions.length - 1;
					viewingCommit = '';
				} catch {
					// Non bloquant
				}
			}
		} catch (e: any) {
			toast.error($i18n.t('echo.codex.save_error', { message: e.message || '' }));
		} finally {
			isSaving = false;
		}
	};

	const handleDeleteEntry = async (
		targetPath: string,
		isDir = false,
		event?: MouseEvent,
		displayLabel?: string
	) => {
		event?.stopPropagation();
		if (!canDeleteEntry(isDir) || !targetPath || isDeleting) return;
		const labelForConfirm = displayLabel || targetPath;
		const ws = selectedWorkspace;
		const confirmMsg =
			ws === 'files'
				? $i18n.t('echo.codex.detach_confirm', { path: labelForConfirm })
				: ws === 'plans'
					? $i18n.t('echo.codex.delete_plan_confirm', { path: labelForConfirm })
					: isDir
						? $i18n.t('echo.codex.delete_dir_confirm', { path: labelForConfirm })
						: $i18n.t('echo.codex.delete_file_confirm', { path: labelForConfirm });
		const actionLabel =
			ws === 'files' ? $i18n.t('echo.codex.detach_action') : $i18n.t('echo.common.delete');
		openConfirm({
			title: actionLabel,
			message: confirmMsg,
			confirmLabel: actionLabel,
			onConfirm: async () => {
				const token = getEchoToken();
				const targetCid = getEffectiveChatId();
				if (!token || !targetCid) return;

				isDeleting = true;
				try {
					const res = await deleteEchoCodexFile(token, targetCid, ws, targetPath);
					toast.success(
						ws === 'files'
							? $i18n.t('echo.codex.detach_success')
							: isDir
								? $i18n.t('echo.codex.delete_dir_success')
								: $i18n.t('echo.codex.delete_file_success')
					);
					const deletedList: string[] = Array.isArray(res?.deleted) ? res.deleted : [];
					if (
						selectedPath === targetPath ||
						(isDir && selectedPath.startsWith(targetPath + '/')) ||
						deletedList.includes(selectedPath)
					) {
						selectedPath = '';
						fileContent = '';
						savedFileContent = '';
						fileMeta = null;
						resetVersionState();
						resetEditorLanguageState();
						resetAiState();
						revokePreviewBlob();
						resetOfficePreview();
					}
					if (ws === 'files') {
						echoCodexDetachedFile.set({
							chatId: targetCid,
							path: targetPath,
							detachedFileIds: Array.isArray(res?.detached_file_ids) ? res.detached_file_ids : [],
							ts: Date.now()
						});
					}
					await loadTree(currentDirPath);
				} catch (e: any) {
					toast.error($i18n.t('echo.codex.delete_error', { message: e.message || '' }));
				} finally {
					isDeleting = false;
				}
			}
		});
	};

	const handleMkdir = () => {
		if (!isWritable) return;
		const defaultPrefix = currentDirPath ? `${currentDirPath}/` : '';
		openPrompt({
			title: $i18n.t('echo.codex.new_folder_tooltip'),
			message: $i18n.t('echo.codex.mkdir_prompt'),
			inputValue: defaultPrefix,
			confirmLabel: $i18n.t('echo.common.confirm'),
			onConfirm: async (folderPath) => {
				if (!folderPath || !folderPath.trim()) return;
				const cleanFolder = folderPath.trim().replace(/^\/+|\/+$/g, '');
				if (!cleanFolder) return;
				const token = localStorage?.token;
				const targetCid = getEffectiveChatId();
				if (!token || !targetCid) return;

				isMutating = true;
				try {
					await mkdirEchoCodex(token, targetCid, selectedWorkspace, cleanFolder);
					toast.success($i18n.t('echo.codex.mkdir_success', { path: cleanFolder }));
					await loadTree(currentDirPath);
				} catch (e: any) {
					toast.error($i18n.t('echo.codex.mkdir_error', { message: e.message || '' }));
				} finally {
					isMutating = false;
				}
			}
		});
	};

	const handleNewFile = () => {
		if (!isWritable) return;
		const defaultPrefix = currentDirPath ? `${currentDirPath}/` : '';
		openPrompt({
			title: $i18n.t('echo.codex.new_file_tooltip'),
			message: $i18n.t('echo.codex.new_file_prompt'),
			inputValue: defaultPrefix,
			confirmLabel: $i18n.t('echo.common.confirm'),
			onConfirm: async (filePath) => {
				if (!filePath || !filePath.trim()) return;
				const trimmed = filePath.trim().replace(/^\/+/, '');
				if (!trimmed || trimmed.endsWith('/')) {
					toast.error($i18n.t('echo.codex.invalid_file_path'));
					return;
				}
				const token = localStorage?.token;
				const targetCid = getEffectiveChatId();
				if (!token || !targetCid) return;

				isMutating = true;
				try {
					await saveEchoCodexFile(token, targetCid, {
						workspace: selectedWorkspace,
						path: trimmed,
						content: '',
						message: `Create ${trimmed} via Codex UI`
					});
					toast.success($i18n.t('echo.codex.new_file_success', { path: trimmed }));
					await loadTree(currentDirPath);
					await selectFile(trimmed, true);
				} catch (e: any) {
					toast.error($i18n.t('echo.codex.new_file_error', { message: e.message || '' }));
				} finally {
					isMutating = false;
				}
			}
		});
	};

	const uploadFilesList = async (files: FileList | File[]) => {
		if (!isWritable || !files || files.length === 0) return;
		const token = localStorage?.token;
		const targetCid = getEffectiveChatId();
		if (!token || !targetCid) return;

		isUploading = true;
		let uploadedCount = 0;
		let lastUploadedPath = '';
		try {
			for (const file of Array.from(files)) {
				const res = await uploadEchoCodexFile(
					token,
					targetCid,
					selectedWorkspace,
					file,
					currentDirPath
				);
				uploadedCount += 1;
				lastUploadedPath = res?.path || (currentDirPath ? `${currentDirPath}/${file.name}` : file.name);
			}
			if (uploadedCount > 0) {
				toast.success(
					uploadedCount === 1
						? $i18n.t('echo.codex.upload_single_success', { path: lastUploadedPath })
						: $i18n.t('echo.codex.upload_multi_success', { count: uploadedCount })
				);
				await loadTree(currentDirPath);
				if (lastUploadedPath) {
					await selectFile(lastUploadedPath);
				}
			}
		} catch (e: any) {
			toast.error($i18n.t('echo.codex.upload_error', { message: e.message || '' }));
		} finally {
			isUploading = false;
		}
	};

	const handleUploadChange = async (event: Event) => {
		const input = event.currentTarget as HTMLInputElement;
		if (input?.files?.length) {
			await uploadFilesList(input.files);
		}
		if (input) input.value = '';
	};

	const handleTreeDrop = async (event: DragEvent) => {
		event.preventDefault();
		isDraggingOver = false;
		if (!isWritable) return;
		const files = event.dataTransfer?.files;
		if (files && files.length > 0) {
			await uploadFilesList(files);
		}
	};

	const startInlineRename = async (entryPath: string, entryName: string, event?: MouseEvent) => {
		event?.stopPropagation();
		if (!isWritable || isMutating) return;
		renamingEntryPath = entryPath;
		renamingDraftName = entryName;
		await tick();
		renameInputRef?.focus();
		renameInputRef?.select();
	};

	const cancelInlineRename = () => {
		renamingEntryPath = '';
		renamingDraftName = '';
	};

	const commitInlineRename = async (oldPath: string, oldName: string, isDir = false) => {
		if (isSubmittingRename || renamingEntryPath !== oldPath) return;
		const rawNew = renamingDraftName.trim().replace(/^\/+|\/+$/g, '');
		if (!rawNew || rawNew === oldName || rawNew === oldPath) {
			cancelInlineRename();
			return;
		}
		let cleanNew = rawNew;
		if (!rawNew.includes('/')) {
			const lastSlash = oldPath.lastIndexOf('/');
			cleanNew = lastSlash >= 0 ? `${oldPath.slice(0, lastSlash)}/${rawNew}` : rawNew;
		}
		if (cleanNew === oldPath) {
			cancelInlineRename();
			return;
		}
		const token = getEchoToken();
		const targetCid = getEffectiveChatId();
		if (!token || !targetCid) {
			cancelInlineRename();
			return;
		}

		isSubmittingRename = true;
		isMutating = true;
		renamingEntryPath = '';
		renamingDraftName = '';
		try {
			await renameEchoCodex(token, targetCid, selectedWorkspace, oldPath, cleanNew);
			toast.success($i18n.t('echo.codex.rename_success', { path: cleanNew }));
			let renamedSelectedPath = '';
			if (selectedPath === oldPath) {
				selectedPath = cleanNew;
				renamedSelectedPath = cleanNew;
				resetEditorLanguageState();
				resetOfficePreview();
			} else if (isDir && selectedPath.startsWith(oldPath + '/')) {
				selectedPath = cleanNew + selectedPath.slice(oldPath.length);
				renamedSelectedPath = selectedPath;
				resetEditorLanguageState();
				resetOfficePreview();
			}
			await loadTree(currentDirPath);
			if (
				renamedSelectedPath &&
				viewMode === 'preview' &&
				computePreviewCapabilities(renamedSelectedPath, fileMeta).kind === 'office'
			) {
				void loadOfficePreview(targetCid, selectedWorkspace, renamedSelectedPath);
			}
		} catch (e: any) {
			toast.error($i18n.t('echo.codex.rename_error', { message: e.message || '' }));
		} finally {
			isSubmittingRename = false;
			isMutating = false;
		}
	};

	const confirmRestoreFile = (cleanTargetFile: string, commitHash: string) => {
		const shortCommit = commitHash.slice(0, 8);
		openConfirm({
			title: $i18n.t('echo.codex.restore_btn'),
			message: $i18n.t('echo.codex.restore_confirm', {
				path: cleanTargetFile,
				commit: shortCommit
			}),
			confirmLabel: $i18n.t('echo.codex.restore_btn'),
			onConfirm: async () => {
				const token = localStorage?.token;
				const targetCid = getEffectiveChatId();
				if (!token || !targetCid) return;

				isMutating = true;
				try {
					await restoreEchoCodexFile(token, targetCid, selectedWorkspace, cleanTargetFile, commitHash);
					toast.success($i18n.t('echo.codex.restore_success', { commit: shortCommit }));
					await loadTree();
					await selectFile(cleanTargetFile);
				} catch (e: any) {
					toast.error($i18n.t('echo.codex.restore_error', { message: e.message || '' }));
				} finally {
					isMutating = false;
				}
			}
		});
	};

	const handleRestore = (commitHash: string) => {
		if (!isWritable || !commitHash) return;
		if (selectedPath && selectedPath.trim()) {
			confirmRestoreFile(selectedPath.trim(), commitHash);
			return;
		}
		openPrompt({
			title: $i18n.t('echo.codex.restore_btn'),
			message: $i18n.t('echo.codex.restore_prompt'),
			inputValue: '',
			confirmLabel: $i18n.t('echo.common.confirm'),
			onConfirm: (targetFile) => {
				const cleanTargetFile = targetFile.trim();
				if (!cleanTargetFile) return;
				confirmRestoreFile(cleanTargetFile, commitHash);
			}
		});
	};

	const handleDownload = async () => {
		const targetCid = getEffectiveChatId();
		if (!selectedPath || loadingFile || !targetCid) return;
		try {
			let blob: Blob;
			if (!isHistoryMode && !fileMeta?.is_binary && isDirty) {
				blob = new Blob([fileContent], {
					type: fileMeta?.mime || 'text/plain;charset=utf-8'
				});
			} else {
				const token = getEchoToken();
				if (!token) return;
				blob = await downloadEchoCodexFileBlob(
					token,
					targetCid,
					selectedWorkspace,
					selectedPath,
					undefined,
					activeCommitSha
				);
			}
			const url = URL.createObjectURL(blob);
			const a = document.createElement('a');
			a.href = url;
			a.download = (selectedDisplayName || selectedPath).split('/').pop() || 'download';
			document.body.appendChild(a);
			a.click();
			a.remove();
			URL.revokeObjectURL(url);
		} catch (e: any) {
			toast.error($i18n.t('echo.codex.download_error', { message: e.message || '' }));
		}
	};

	const handleExportWorkspaceZip = async () => {
		const targetCid = getEffectiveChatId();
		if (isExportingWorkspace || !canExportWorkspace || !targetCid) return;
		const token = getEchoToken();
		if (!token) {
			toast.error($i18n.t('echo.codex.unauthenticated'));
			return;
		}
		isExportingWorkspace = true;
		const toastId = toast.loading(
			$i18n.t('echo.codex.export_preparing', { filename: `${selectedWorkspace}_${targetCid}.zip` })
		);
		try {
			const ticketRes = await createEchoCodexExportTicket(token, targetCid, selectedWorkspace);
			const url = buildEchoCodexExportDownloadUrl(ticketRes.ticket);
			const filename = ticketRes.filename || `${selectedWorkspace}_${targetCid}.zip`;
			const a = document.createElement('a');
			a.href = url;
			a.download = filename;
			a.rel = 'noopener';
			document.body.appendChild(a);
			a.click();
			a.remove();
			toast.success($i18n.t('echo.codex.export_started', { filename }), { id: toastId });
		} catch (e: any) {
			toast.error(e?.message || $i18n.t('echo.codex.export_error'), { id: toastId });
		} finally {
			isExportingWorkspace = false;
		}
	};

	const updateDomSelection = () => {
		const sel = window.getSelection();
		if (!sel || sel.isCollapsed || !editorViewportRef) {
			domSelectionText = '';
			return;
		}
		const anchorEl = sel.anchorNode
			? sel.anchorNode instanceof Element
				? sel.anchorNode
				: sel.anchorNode.parentElement
			: null;
		if (
			sel.anchorNode &&
			editorViewportRef.contains(sel.anchorNode) &&
			!anchorEl?.closest('.cm-editor')
		) {
			domSelectionText = sel.toString();
		} else {
			domSelectionText = '';
		}
	};

	$: activeTextareaSelection =
		viewMode === 'code' && !fileMeta?.is_binary && aiPendingContent === null ? editorSelection : '';
	$: activeSelectionText = activeTextareaSelection || domSelectionText;
	$: activeSelectionLength = activeSelectionText.length;
	$: canCopy = Boolean(
		selectedPath &&
			!loadingFile &&
			(viewMode === 'preview' && previewCaps.kind === 'office'
				? Boolean(officePreviewMarkdown)
				: !(viewMode === 'preview' && ['pdf', 'audio', 'video'].includes(previewCaps.kind)) &&
					!(
						fileMeta?.is_binary &&
						!(viewMode === 'preview' && previewCaps.kind === 'image') &&
						!fileMeta?.hex_preview
					))
	);
	$: canPrint = Boolean(
		selectedPath &&
			!loadingFile &&
			(viewMode === 'preview' && previewCaps.kind === 'office'
				? Boolean(officePreviewMarkdown)
				: !(viewMode === 'preview' && ['audio', 'video'].includes(previewCaps.kind)) &&
					!(
						fileMeta?.is_binary &&
						!(viewMode === 'preview' && ['image', 'pdf'].includes(previewCaps.kind)) &&
						!fileMeta?.hex_preview
					))
	);
	$: copyButtonTitle = !selectedPath
		? $i18n.t('echo.codex.copy_no_file')
		: activeSelectionLength > 0
			? $i18n.t('echo.codex.copy_selection', { count: activeSelectionLength })
			: viewMode === 'preview' && previewCaps.kind === 'image'
				? $i18n.t('echo.codex.copy_image_png')
				: viewMode === 'preview' &&
					  (previewCaps.kind === 'markdown' || previewCaps.kind === 'office')
					? $i18n.t('echo.codex.copy_rendered')
					: $i18n.t('echo.codex.copy_full_file');

	const triggerCopyFeedback = () => {
		copySuccess = true;
		if (copySuccessTimer) clearTimeout(copySuccessTimer);
		copySuccessTimer = setTimeout(() => {
			copySuccess = false;
			copySuccessTimer = null;
		}, 1500);
	};

	const writePlainTextClipboard = async (text: string): Promise<boolean> => {
		if (navigator.clipboard?.writeText && window.isSecureContext) {
			try {
				await navigator.clipboard.writeText(text);
				return true;
			} catch {
				// fallback below
			}
		}
		const ta = document.createElement('textarea');
		ta.value = text;
		ta.style.position = 'fixed';
		ta.style.left = '-9999px';
		ta.style.opacity = '0';
		document.body.appendChild(ta);
		ta.focus();
		ta.select();
		let ok = false;
		try {
			ok = document.execCommand('copy');
		} catch {
			ok = false;
		} finally {
			ta.remove();
		}
		return ok;
	};

	const writeRichHtmlClipboard = async (html: string, plainText: string): Promise<boolean> => {
		if (navigator.clipboard?.write && typeof ClipboardItem !== 'undefined' && window.isSecureContext) {
			try {
				await navigator.clipboard.write([
					new ClipboardItem({
						'text/html': new Blob([html], { type: 'text/html' }),
						'text/plain': new Blob([plainText], { type: 'text/plain' })
					})
				]);
				return true;
			} catch {
				// fallback below
			}
		}
		const container = document.createElement('div');
		container.innerHTML = html;
		container.style.position = 'fixed';
		container.style.left = '-9999px';
		container.style.opacity = '0';
		container.style.pointerEvents = 'none';
		document.body.appendChild(container);
		let ok = false;
		try {
			const range = document.createRange();
			range.selectNodeContents(container);
			const sel = window.getSelection();
			if (sel) {
				sel.removeAllRanges();
				sel.addRange(range);
				ok = document.execCommand('copy');
				sel.removeAllRanges();
			}
		} catch {
			ok = false;
		} finally {
			container.remove();
		}
		if (ok) return true;
		return writePlainTextClipboard(plainText);
	};

	const handleCopy = async () => {
		if (!canCopy || !selectedPath) return;

		if (viewMode === 'preview' && previewCaps.kind === 'image') {
			if (!navigator.clipboard?.write || typeof ClipboardItem === 'undefined' || !window.isSecureContext) {
				toast.error($i18n.t('echo.codex.copy_image_https_required'));
				return;
			}
			const token = getEchoToken();
			const targetCid = getEffectiveChatId();
			const pngBlobPromise: Promise<Blob> = (async () => {
				let rawBlob: Blob;
				if (previewBlobUrl) {
					const resp = await fetch(previewBlobUrl);
					rawBlob = await resp.blob();
				} else if (token && targetCid) {
					rawBlob = await downloadEchoCodexFileBlob(
						token,
						targetCid,
						selectedWorkspace,
						selectedPath,
						undefined,
						activeCommitSha
					);
				} else {
					throw new Error($i18n.t('echo.codex.image_source_unavailable'));
				}
				if (rawBlob.type === 'image/png') {
					return rawBlob;
				}
				const objUrl = URL.createObjectURL(rawBlob);
				try {
					const img = await new Promise<HTMLImageElement>((resolve, reject) => {
						const image = new Image();
						image.onload = () => resolve(image);
						image.onerror = () => reject(new Error($i18n.t('echo.codex.image_load_error')));
						image.src = objUrl;
					});
					const canvas = document.createElement('canvas');
					canvas.width = img.naturalWidth || img.width;
					canvas.height = img.naturalHeight || img.height;
					const ctx = canvas.getContext('2d');
					if (!ctx) throw new Error($i18n.t('echo.codex.canvas_unavailable'));
					ctx.drawImage(img, 0, 0);
					const pngBlob = await new Promise<Blob | null>((resolve) =>
						canvas.toBlob((b) => resolve(b), 'image/png')
					);
					if (!pngBlob) throw new Error($i18n.t('echo.codex.png_conversion_error'));
					return pngBlob;
				} finally {
					URL.revokeObjectURL(objUrl);
				}
			})();
			try {
				await navigator.clipboard.write([new ClipboardItem({ 'image/png': pngBlobPromise })]);
				triggerCopyFeedback();
				toast.success($i18n.t('echo.codex.image_copied'));
			} catch (e: any) {
				toast.error($i18n.t('echo.codex.image_copy_error', { message: e?.message || '' }));
			}
			return;
		}

		if (viewMode === 'preview' && (previewCaps.kind === 'markdown' || previewCaps.kind === 'office')) {
			const sel = window.getSelection();
			if (
				sel &&
				!sel.isCollapsed &&
				sel.rangeCount > 0 &&
				previewContainerRef &&
				sel.anchorNode &&
				previewContainerRef.contains(sel.anchorNode)
			) {
				const selText = sel.toString();
				const div = document.createElement('div');
				div.appendChild(sel.getRangeAt(0).cloneContents());
				div.querySelectorAll('button').forEach((b) => b.remove());
				const ok = await writeRichHtmlClipboard(div.innerHTML, selText);
				if (ok) {
					triggerCopyFeedback();
					toast.success($i18n.t('echo.codex.selection_copied', { count: selText.length }));
				} else {
					toast.error($i18n.t('echo.codex.clipboard_error'));
				}
				return;
			}
			if (previewContainerRef) {
				const clone = previewContainerRef.cloneNode(true) as HTMLDivElement;
				clone.querySelectorAll('button').forEach((b) => b.remove());
				const ok = await writeRichHtmlClipboard(
					clone.innerHTML,
					clone.innerText || (previewCaps.kind === 'office' ? officePreviewMarkdown : fileContent)
				);
				if (ok) {
					triggerCopyFeedback();
					toast.success($i18n.t('echo.codex.rendered_copied'));
				} else {
					toast.error($i18n.t('echo.codex.clipboard_error'));
				}
				return;
			}
		}

		if (viewMode === 'code' && !fileMeta?.is_binary && aiPendingContent === null) {
			const liveSel = codexEditorRef?.getSelection() || editorSelection;
			if (liveSel) {
				const ok = await writePlainTextClipboard(liveSel);
				if (ok) {
					triggerCopyFeedback();
					toast.success($i18n.t('echo.codex.selection_copied', { count: liveSel.length }));
				} else {
					toast.error($i18n.t('echo.codex.clipboard_error'));
				}
			} else {
				const ok = await writePlainTextClipboard(fileContent);
				if (ok) {
					triggerCopyFeedback();
					toast.success($i18n.t('echo.codex.file_copied'));
				} else {
					toast.error($i18n.t('echo.codex.clipboard_error'));
				}
			}
			return;
		}

		if (domSelectionText) {
			const ok = await writePlainTextClipboard(domSelectionText);
			if (ok) {
				triggerCopyFeedback();
				toast.success($i18n.t('echo.codex.selection_copied', { count: domSelectionText.length }));
			} else {
				toast.error($i18n.t('echo.codex.clipboard_error'));
			}
		} else {
			const fullText = aiPendingContent ?? (fileMeta?.is_binary ? fileMeta.hex_preview || '' : fileContent);
			const ok = await writePlainTextClipboard(fullText);
			if (ok) {
				triggerCopyFeedback();
				toast.success($i18n.t('echo.codex.file_copied'));
			} else {
				toast.error($i18n.t('echo.codex.clipboard_error'));
			}
		}
	};

	const escapeHtml = (text: string): string =>
		text
			.replace(/&/g, '&amp;')
			.replace(/</g, '&lt;')
			.replace(/>/g, '&gt;')
			.replace(/"/g, '&quot;')
			.replace(/'/g, '&#39;');

	const buildHtmlPreviewSrcdoc = (rawHtml: string): string => {
		const printHook =
			'<' +
			'script>' +
			"window.addEventListener('message',function(e){if(e&&e.data==='echo-codex-print')window.print();});" +
			'<' +
			'/script>';
		return `${printHook}${rawHtml}`;
	};

	const printViaHiddenIframe = (docTitle: string, bodyHtml: string, waitImages = false) => {
		if (activePrintIframe) {
			activePrintIframe.remove();
			activePrintIframe = null;
		}
		const iframe = document.createElement('iframe');
		iframe.style.position = 'fixed';
		iframe.style.right = '0';
		iframe.style.bottom = '0';
		iframe.style.width = '0';
		iframe.style.height = '0';
		iframe.style.border = '0';
		iframe.style.visibility = 'hidden';
		activePrintIframe = iframe;

		const headLinks = Array.from(document.head.querySelectorAll('link[rel="stylesheet"]'))
			.map((link) => link.outerHTML)
			.join('\n');

		const cleanup = () => {
			if (activePrintIframe === iframe) {
				activePrintIframe = null;
			}
			iframe.remove();
		};

		let printed = false;
		const triggerPrint = () => {
			if (printed) return;
			printed = true;
			const win = iframe.contentWindow;
			if (!win) {
				cleanup();
				return;
			}
			win.addEventListener('afterprint', cleanup, { once: true });
			setTimeout(cleanup, 60000);
			win.focus();
			win.print();
		};

		iframe.onload = () => {
			const doc = iframe.contentDocument;
			if (!waitImages || !doc) {
				triggerPrint();
				return;
			}
			const imgs = Array.from(doc.querySelectorAll('img'));
			if (imgs.length === 0) {
				triggerPrint();
				return;
			}
			let pending = imgs.length;
			const doneOne = () => {
				pending -= 1;
				if (pending <= 0) triggerPrint();
			};
			for (const img of imgs) {
				if (img.complete) {
					doneOne();
				} else {
					img.addEventListener('load', doneOne, { once: true });
					img.addEventListener('error', doneOne, { once: true });
				}
			}
		};

		iframe.srcdoc = `<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8" />
<title>${escapeHtml(docTitle)}</title>
${headLinks}
<style>
@page { margin: 15mm; }
html, body { background: #ffffff !important; color: #111827 !important; margin: 0; padding: 0; font-family: system-ui, -apple-system, sans-serif; }
.print-header { font-family: ui-monospace, monospace; font-size: 12px; font-weight: 600; color: #374151; border-bottom: 1px solid #d1d5db; padding-bottom: 6px; margin-bottom: 12px; }
pre { background: #f9fafb !important; color: #111827 !important; border: 1px solid #e5e7eb; border-radius: 6px; padding: 12px; font-family: ui-monospace, monospace; font-size: 11px; line-height: 1.5; white-space: pre-wrap; word-break: break-word; }
table { width: 100%; border-collapse: collapse; font-size: 11px; }
thead { display: table-header-group; }
th, td { border: 1px solid #d1d5db; padding: 4px 8px; text-align: left; color: #111827 !important; }
th { background: #f3f4f6 !important; font-weight: 600; }
blockquote { border-left: 3px solid #d1d5db; padding-left: 10px; color: #374151; }
img, svg { max-width: 100%; height: auto; }
.prose { color: #111827 !important; max-width: none !important; }
</style>
</head>
<body>${bodyHtml}</body>
</html>`;
		document.body.appendChild(iframe);
	};

	const handlePrint = () => {
		if (!canPrint || !selectedPath) return;

		if (viewMode === 'preview' && previewCaps.kind === 'pdf') {
			if (pdfIframeRef?.contentWindow) {
				pdfIframeRef.contentWindow.focus();
				pdfIframeRef.contentWindow.print();
			}
			return;
		}

		if (viewMode === 'preview' && previewCaps.kind === 'html') {
			if (htmlIframeRef?.contentWindow) {
				htmlIframeRef.contentWindow.postMessage('echo-codex-print', '*');
			}
			return;
		}

		const printLabel = selectedDisplayName || selectedPath;

		if (
			viewMode === 'preview' &&
			(previewCaps.kind === 'markdown' || previewCaps.kind === 'office') &&
			previewContainerRef
		) {
			const clone = previewContainerRef.cloneNode(true) as HTMLDivElement;
			clone.querySelectorAll('button').forEach((b) => b.remove());
			printViaHiddenIframe(printLabel, `<div class="prose">${clone.innerHTML}</div>`);
			return;
		}

		if (viewMode === 'preview' && previewCaps.kind === 'csv') {
			if (csvRows.length === 0) {
				printViaHiddenIframe(printLabel, `<div class="print-header">${escapeHtml(printLabel)}</div><p>${escapeHtml($i18n.t('echo.codex.empty_table'))}</p>`);
				return;
			}
			const thead = `<thead><tr>${csvRows[0].map((h) => `<th>${escapeHtml(h)}</th>`).join('')}</tr></thead>`;
			const tbody = `<tbody>${csvRows
				.slice(1)
				.map((r) => `<tr>${r.map((c) => `<td>${escapeHtml(c)}</td>`).join('')}</tr>`)
				.join('')}</tbody>`;
			printViaHiddenIframe(
				printLabel,
				`<div class="print-header">${escapeHtml(printLabel)}</div><table>${thead}${tbody}</table>`
			);
			return;
		}

		if (viewMode === 'preview' && previewCaps.kind === 'image' && previewBlobUrl) {
			printViaHiddenIframe(
				printLabel,
				`<div style="text-align:center;"><img src="${escapeHtml(previewBlobUrl)}" alt="${escapeHtml(printLabel)}" /></div>`,
				true
			);
			return;
		}

		if (viewMode === 'preview' && previewCaps.kind === 'svg') {
			printViaHiddenIframe(printLabel, `<div style="text-align:center;">${fileContent}</div>`);
			return;
		}

		const text = aiPendingContent ?? (fileMeta?.is_binary ? fileMeta.hex_preview || '' : fileContent);
		printViaHiddenIframe(
			printLabel,
			`<div class="print-header">${escapeHtml(printLabel)}</div><pre>${escapeHtml(text)}</pre>`
		);
	};

	const handleChatSwitch = (targetCid: string) => {
		const nextCross = targetCid && targetCid !== chatId ? targetCid : '';
		if (nextCross === crossReadChatId) return;
		crossReadChatId = nextCross;
		currentDirPath = '';
		selectedPath = '';
		fileContent = '';
		savedFileContent = '';
		fileMeta = null;
		viewMode = 'code';
		resetVersionState();
		resetEditorLanguageState();
		resetAiState();
		revokePreviewBlob();
		resetOfficePreview();
		void loadTree('', Boolean(nextCross));
	};

	const exitCrossRead = () => {
		handleChatSwitch('');
	};

	const handleAiEdit = async (quickAction?: QuickActionId, quickLabel?: string) => {
		if (!canEdit || !selectedPath || fileMeta?.is_binary || isAiEditing) return;
		const instr = quickAction ? quickLabel || quickAction : aiInstruction.trim();
		if (!instr && !quickAction) return;
		const token = localStorage?.token;
		const targetCid = getEffectiveChatId();
		if (!token || !targetCid) return;

		isAiEditing = true;
		try {
			const res = await aiEditEchoCodexFile(token, targetCid, {
				workspace: selectedWorkspace,
				path: selectedPath,
				instruction: quickAction ? undefined : instr,
				quick_action: quickAction,
				content: fileContent,
				selection: editorSelection ? editorSelection : null,
				model: aiModel,
				language: activeLanguage
			});
			aiLastInstruction = instr;
			aiUsedModel = res.model_used || aiModel;
			if (res.model_used && res.model_used !== aiModel && AI_MODELS.some((m) => m.id === res.model_used)) {
				aiModel = res.model_used;
				const usedModel = AI_MODELS.find((m) => m.id === res.model_used);
				const usedLabel = usedModel ? $i18n.t(usedModel.labelKey) : res.model_used;
				toast.success($i18n.t('echo.codex.ai_cascade_success', { model: usedLabel }));
			}
			aiPendingContent = res.modified_content;
			aiDiffViewMode = 'diff';
			if (!quickAction) {
				aiInstruction = '';
			}
		} catch (e: any) {
			toast.error($i18n.t('echo.codex.ai_edit_error', { message: e.message || '' }));
		} finally {
			isAiEditing = false;
		}
	};

	const acceptAiDiffAndSave = async () => {
		if (aiPendingContent === null) return;
		fileContent = aiPendingContent;
		if (currentWsObj.versioned) {
			commitMessage = `AI: ${aiLastInstruction.slice(0, 60)}`;
		}
		resetAiState();
		await handleSave();
	};

	const applyAiDiffToEditor = () => {
		if (aiPendingContent === null) return;
		fileContent = aiPendingContent;
		if (currentWsObj.versioned && !commitMessage.trim()) {
			commitMessage = `AI: ${aiLastInstruction.slice(0, 60)}`;
		}
		resetAiState();
	};

	const rejectAiDiff = () => {
		resetAiState();
	};

	interface DiffLine {
		type: 'same' | 'add' | 'del';
		text: string;
		oldLine?: number;
		newLine?: number;
	}

	const computeLineDiff = (beforeText: string, afterText: string): DiffLine[] => {
		const aLines = beforeText.split('\n');
		const bLines = afterText.split('\n');
		const n = aLines.length;
		const m = bLines.length;

		// Fallback simple si > 2500 lignes ou matrice trop grande
		if (n > 2500 || m > 2500 || n * m > 2_500_000) {
			const out: DiffLine[] = [];
			const maxLen = Math.max(n, m);
			for (let i = 0; i < maxLen; i++) {
				const a = aLines[i];
				const b = bLines[i];
				if (a === b && a !== undefined) {
					out.push({ type: 'same', text: a, oldLine: i + 1, newLine: i + 1 });
				} else {
					if (a !== undefined) out.push({ type: 'del', text: a, oldLine: i + 1 });
					if (b !== undefined) out.push({ type: 'add', text: b, newLine: i + 1 });
				}
			}
			return out;
		}

		// LCS DP compacte (Int32Array par ligne)
		const dp: Int32Array[] = Array.from({ length: n + 1 }, () => new Int32Array(m + 1));
		for (let i = n - 1; i >= 0; i--) {
			const row = dp[i];
			const nextRow = dp[i + 1];
			const aLine = aLines[i];
			for (let j = m - 1; j >= 0; j--) {
				if (aLine === bLines[j]) {
					row[j] = nextRow[j + 1] + 1;
				} else {
					row[j] = nextRow[j] >= row[j + 1] ? nextRow[j] : row[j + 1];
				}
			}
		}

		const result: DiffLine[] = [];
		let i = 0;
		let j = 0;
		while (i < n && j < m) {
			if (aLines[i] === bLines[j]) {
				result.push({ type: 'same', text: aLines[i], oldLine: i + 1, newLine: j + 1 });
				i++;
				j++;
			} else if (dp[i + 1][j] >= dp[i][j + 1]) {
				result.push({ type: 'del', text: aLines[i], oldLine: i + 1 });
				i++;
			} else {
				result.push({ type: 'add', text: bLines[j], newLine: j + 1 });
				j++;
			}
		}
		while (i < n) {
			result.push({ type: 'del', text: aLines[i], oldLine: i + 1 });
			i++;
		}
		while (j < m) {
			result.push({ type: 'add', text: bLines[j], newLine: j + 1 });
			j++;
		}
		return result;
	};

	$: aiDiffLines = aiPendingContent !== null ? computeLineDiff(fileContent, aiPendingContent) : [];

	const applyCodexTarget = (target: NonNullable<typeof $echoCodexTarget>) => {
		if (typeof target.showFileExplorer === 'boolean') {
			showTreePanel = target.showFileExplorer;
		}
		if (target.targetChatId && target.targetChatId !== chatId) {
			crossReadChatId = target.targetChatId;
		} else {
			crossReadChatId = '';
		}
		if (target.workspace && workspaces.some((w) => w.id === target.workspace)) {
			selectedWorkspace = target.workspace;
		}
		const targetFile = target.file ? String(target.file).replace(/^\/+/, '') : '';
		const lastSlash = targetFile.lastIndexOf('/');
		currentDirPath = lastSlash > 0 ? targetFile.slice(0, lastSlash) : '';
		void (async () => {
			await loadChats();
			await loadTree(
				currentDirPath,
				!target.workspace && !targetFile && Boolean(crossReadChatId)
			);
			if (targetFile) {
				await selectFile(targetFile, false, target.showFileExplorer === true);
				const wsObj = workspaces.find((w) => w.id === selectedWorkspace);
				if (target.commitHash && wsObj?.versioned) {
					const token = getEchoToken();
					const targetCid = getEffectiveChatId();
					if (token && targetCid) {
						try {
							const logRes = await getEchoCodexLog(
								token,
								targetCid,
								selectedWorkspace,
								targetFile,
								100
							);
							const rawLogs: EchoCodexVersionEntry[] =
								logRes?.logs || logRes?.commits || (Array.isArray(logRes) ? logRes : []);
							versions = [...rawLogs].reverse();
						} catch {
							// Non bloquant
						}
					}
					const c = target.commitHash;
					const matchedIdx = versions.findIndex(
						(v) => v.hash_full === c || v.hash_full.startsWith(c) || v.hash === c
					);
					const matched = matchedIdx >= 0 ? versions[matchedIdx] : null;
					await loadRevision(
						matched?.hash_full || target.commitHash,
						matchedIdx >= 0 ? matchedIdx : undefined
					);
				}
			}
		})();
	};

	// Réaction au routage ciblé ($echoCodexTarget)
	$: if ($echoCodexTarget && $echoCodexTarget.chatId === chatId) {
		const target = $echoCodexTarget;
		echoCodexTarget.set(null);
		applyCodexTarget(target);
	}

	onMount(() => {
		document.addEventListener('selectionchange', updateDomSelection);
		if (getEffectiveChatId() && $echoCodexTarget?.chatId !== chatId) {
			void loadChats();
			void loadTree(currentDirPath);
		}
	});
</script>

<div class="flex flex-col h-full bg-white dark:bg-gray-900 text-gray-800 dark:text-gray-100 overflow-hidden">
	<input
		type="file"
		multiple
		class="hidden"
		bind:this={fileUploadInput}
		on:change={handleUploadChange}
	/>
	<!-- Bannière lecture croisée -->
	{#if isCrossRead}
		<div class="flex items-center justify-between gap-2 px-4 py-1.5 bg-amber-50 dark:bg-amber-950/40 border-b border-amber-200 dark:border-amber-800 text-xs text-amber-800 dark:text-amber-200 shrink-0">
			<span class="font-medium truncate">
				{$i18n.t('echo.codex.cross_read_banner')} « <span class="font-semibold">{crossReadChatTitle}</span> » (<code class="font-mono">{crossReadChatId.slice(0, 8)}</code>)
			</span>
			<button
				type="button"
				on:click={exitCrossRead}
				class="px-2 py-0.5 rounded bg-amber-600 hover:bg-amber-700 text-white font-semibold shrink-0"
			>
				{$i18n.t('echo.codex.exit_cross_read')}
			</button>
		</div>
	{/if}

	<!-- Barre de contrôle supérieure -->
	<div class="flex flex-wrap items-center justify-between gap-2 px-4 py-2.5 border-b border-gray-200 dark:border-gray-800 bg-gray-50 dark:bg-gray-850 shrink-0">
		<div class="flex flex-wrap items-center gap-2 min-w-0">
			<button
				type="button"
				on:click={() => (showTreePanel = !showTreePanel)}
				title={showTreePanel ? $i18n.t('echo.codex.hide_explorer') : $i18n.t('echo.codex.show_explorer')}
				aria-label={showTreePanel ? $i18n.t('echo.codex.hide_explorer') : $i18n.t('echo.codex.show_explorer')}
				aria-pressed={showTreePanel}
				class="p-1.5 rounded-lg border text-xs transition shrink-0 {showTreePanel
					? 'bg-sky-500/10 border-sky-500/30 text-sky-600 dark:text-sky-400'
					: 'bg-white dark:bg-gray-800 border-gray-300 dark:border-gray-700 text-gray-600 dark:text-gray-300 hover:bg-gray-100 dark:hover:bg-gray-700'}"
			>
				<svg class="w-3.5 h-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
					<rect x="3" y="3" width="18" height="18" rx="2" />
					<line x1="9" y1="3" x2="9" y2="21" />
				</svg>
			</button>
			<span class="font-bold text-sm text-gray-900 dark:text-white flex items-center gap-1.5">
				<svg class="w-4 h-4 text-sky-500" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
					<path d="M16.5 9.4 7.55 4.24a1.78 1.78 0 0 0-2.5 1.55v12.42a1.78 1.78 0 0 0 2.5 1.55L16.5 14.6a1.78 1.78 0 0 0 0-3.2z" />
				</svg>
				{$i18n.t('echo.codex.title')}
			</span>

			<!-- Sélecteur de Conversation (Multi-Chat) -->
			<select
				aria-label={$i18n.t('echo.codex.chat_selector_aria')}
				title={$i18n.t('echo.codex.chat_selector_title')}
				class="text-xs bg-white dark:bg-gray-800 border rounded-lg px-2 py-1 font-semibold max-w-[240px] truncate focus:outline-none focus:ring-1 focus:ring-sky-500 {isCrossRead
					? 'border-amber-500/60 text-amber-600 dark:text-amber-400'
					: 'border-gray-300 dark:border-gray-700 text-gray-700 dark:text-gray-200'}"
				value={crossReadChatId}
				on:change={(e) => handleChatSwitch(e.currentTarget.value)}
			>
				<option value="">💬 {$i18n.t('echo.codex.current_chat_option', { title: currentChatTitle })}</option>
				{#if isCrossRead && !otherChats.some((c) => c.id === crossReadChatId)}
					<option value={crossReadChatId}>📂 {crossReadChatTitle} [{$i18n.t('echo.codex.mode_ro')}]</option>
				{/if}
				{#if otherChats.length > 0}
					<optgroup label={$i18n.t('echo.codex.other_chats_optgroup')}>
						{#each otherChats as c (c.id)}
							<option value={c.id}>📂 {c.title} [{$i18n.t('echo.codex.mode_ro')}]</option>
						{/each}
					</optgroup>
				{/if}
			</select>

			<!-- Sélecteur de Workspace -->
			<select
				class="text-xs bg-white dark:bg-gray-800 border border-gray-300 dark:border-gray-700 rounded-lg px-2 py-1 font-semibold text-gray-700 dark:text-gray-200 focus:outline-none focus:ring-1 focus:ring-sky-500"
				bind:value={selectedWorkspace}
				on:change={() => {
					currentDirPath = '';
					selectedPath = '';
					fileContent = '';
					savedFileContent = '';
					fileMeta = null;
					viewMode = 'code';
					resetVersionState();
					resetEditorLanguageState();
					resetAiState();
					revokePreviewBlob();
					resetOfficePreview();
					void loadTree('');
				}}
			>
				{#each workspaces as ws}
					<option value={ws.id}>{ws.label} [{ws.writable && !isCrossRead ? $i18n.t('echo.codex.mode_rw') : $i18n.t('echo.codex.mode_ro')}]</option>
				{/each}
			</select>

			<span
				class="text-[10px] px-1.5 py-0.5 rounded font-mono font-bold {isWritable
					? 'bg-emerald-500/10 text-emerald-600 dark:text-emerald-400 border border-emerald-500/20'
					: 'bg-gray-200 dark:bg-gray-700 text-gray-500'}"
			>
				{isWritable ? $i18n.t('echo.codex.mode_rw') : $i18n.t('echo.codex.mode_ro')}
			</span>
		</div>

		<button
			type="button"
			on:click={handleExportWorkspaceZip}
			disabled={!canExportWorkspace || !effectiveChatId || isExportingWorkspace}
			title={!canExportWorkspace
				? $i18n.t('echo.codex.export_zip_unavailable')
				: !effectiveChatId
					? $i18n.t('echo.codex.session_unavailable')
					: $i18n.t('echo.codex.export_zip_tooltip', {
							workspace: currentWsObj.label,
							filename: `${selectedWorkspace}_${effectiveChatId}.zip`
						})}
			aria-label={$i18n.t('echo.codex.export_zip_aria')}
			class="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg border text-xs font-semibold transition shrink-0 bg-white dark:bg-gray-800 border-gray-300 dark:border-gray-700 text-gray-700 dark:text-gray-200 hover:bg-gray-100 dark:hover:bg-gray-700 disabled:opacity-40 disabled:cursor-not-allowed"
		>
			{#if isExportingWorkspace}
				<EchoSpinner className="w-3.5 h-3.5 text-sky-500" />
			{:else}
				<svg
					class="w-3.5 h-3.5"
					viewBox="0 0 24 24"
					fill="none"
					stroke="currentColor"
					stroke-width="2"
					stroke-linecap="round"
					stroke-linejoin="round"
				>
					<path d="M21 8v13H3V8" />
					<path d="M1 3h22v5H1z" />
					<path d="M10 12h4" />
				</svg>
			{/if}
			<span>{$i18n.t('echo.codex.export_zip_btn')}</span>
		</button>
	</div>

	<!-- Corps splité : Arborescence à gauche, contenu au centre -->
	<div class="flex flex-1 overflow-hidden" bind:clientWidth={splitWidth}>
		{#if showTreePanel}
		<!-- Explorateur arborescent (gauche) -->
		<div
			role="region"
			aria-label={$i18n.t('echo.codex.explorer_aria')}
			style="width: {effectiveTreeWidth}px"
			class="shrink-0 border-r border-gray-200 dark:border-gray-800 bg-gray-50/50 dark:bg-gray-950/40 flex flex-col relative transition-colors {isDraggingOver
				? 'ring-2 ring-inset ring-sky-500 bg-sky-500/5'
				: ''}"
			on:dragover={(e) => {
				if (!isWritable) return;
				e.preventDefault();
				isDraggingOver = true;
			}}
			on:dragleave={() => (isDraggingOver = false)}
			on:drop={handleTreeDrop}
		>
			<div class="p-2 border-b border-gray-200 dark:border-gray-800 flex justify-between items-center text-xs font-semibold text-gray-600 dark:text-gray-400 gap-1">
				<span class="truncate">{$i18n.t('echo.codex.explorer_title')}</span>
				<div class="flex items-center gap-0.5 shrink-0">
					{#if isWritable}
						<button
							type="button"
							class="px-1.5 py-0.5 rounded hover:bg-gray-200 dark:hover:bg-gray-800 text-[11px]"
							on:click={handleNewFile}
							disabled={isMutating || isUploading}
							title={$i18n.t('echo.codex.new_file_tooltip')}
						>
							📄+
						</button>
						<button
							type="button"
							class="px-1.5 py-0.5 rounded hover:bg-gray-200 dark:hover:bg-gray-800 text-[11px]"
							on:click={handleMkdir}
							disabled={isMutating || isUploading}
							title={$i18n.t('echo.codex.new_folder_tooltip')}
						>
							📁+
						</button>
					{/if}
					<button
						type="button"
						class="p-1 hover:text-sky-500"
						on:click={() => {
							void loadChats();
							void loadTree(currentDirPath);
						}}
						title={$i18n.t('echo.codex.refresh_tree_tooltip')}
					>
						<svg class="w-3.5 h-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
							<path d="M21.5 2v6h-6M21.34 15.57a10 10 0 1 1-.57-8.38l5.67-5.67" />
						</svg>
					</button>
				</div>
			</div>

			{#if currentDirPath}
				{@const dirSegments = currentDirPath.split('/').filter(Boolean)}
				<div class="px-2 py-1 border-b border-gray-200 dark:border-gray-800 bg-gray-100/60 dark:bg-gray-900/60 flex items-center gap-1 text-[11px] font-mono overflow-x-auto shrink-0">
					<button
						type="button"
						class="px-1 py-0.5 rounded hover:bg-gray-200 dark:hover:bg-gray-800 text-sky-600 dark:text-sky-400 font-bold shrink-0"
						on:click={() => void navigateToDir(dirSegments.slice(0, -1).join('/'))}
						title={$i18n.t('echo.codex.parent_dir_tooltip')}
					>
						..
					</button>
					<button
						type="button"
						class="px-1 py-0.5 rounded hover:bg-gray-200 dark:hover:bg-gray-800 text-gray-500 shrink-0"
						on:click={() => void navigateToDir('')}
						title={$i18n.t('echo.codex.root_dir_tooltip')}
					>
						/
					</button>
					{#each dirSegments as seg, idx}
						{@const segPath = dirSegments.slice(0, idx + 1).join('/')}
						<span class="text-gray-400">/</span>
						<button
							type="button"
							class="px-1 py-0.5 rounded hover:bg-gray-200 dark:hover:bg-gray-800 truncate {idx === dirSegments.length - 1
								? 'text-gray-900 dark:text-gray-100 font-semibold'
								: 'text-gray-600 dark:text-gray-400'}"
							on:click={() => void navigateToDir(segPath)}
							title={segPath}
						>
							{seg}
						</button>
					{/each}
				</div>
			{/if}

			<div class="flex-1 overflow-y-auto p-1 space-y-0.5">
				{#if loadingTree}
					<div class="p-4 flex justify-center">
						<EchoSpinner className="w-5 h-5 text-sky-500" />
					</div>
				{:else if treeEntries.length === 0}
					<div class="p-4 text-center text-xs text-gray-400 space-y-2">
						<div>{currentDirPath ? $i18n.t('echo.codex.empty_folder') : $i18n.t('echo.codex.empty_workspace')}</div>
						{#if isWritable}
							<div class="flex items-center justify-center gap-1.5">
								<button
									type="button"
									class="px-2 py-1 rounded bg-sky-500/10 hover:bg-sky-500/20 text-sky-600 dark:text-sky-400 text-[11px] font-medium"
									on:click={handleNewFile}
								>
									{$i18n.t('echo.codex.add_file_btn')}
								</button>
								<button
									type="button"
									class="px-2 py-1 rounded bg-gray-200/70 dark:bg-gray-800 hover:bg-gray-300/70 dark:hover:bg-gray-700 text-gray-700 dark:text-gray-300 text-[11px] font-medium"
									on:click={() => fileUploadInput?.click()}
								>
									{$i18n.t('echo.codex.import_btn')}
								</button>
							</div>
						{/if}
					</div>
				{:else}
					{#each treeEntries as entry}
						{@const entryPath = getEntryPath(entry)}
						{@const entryName = getEntryName(entry)}
						{@const isDir = isDirEntry(entry)}
						{@const isDuplicateFile =
							selectedWorkspace === 'files' && !isDir && duplicateFileNames.has(entryName.toLowerCase())}
						{@const entryShortId = getEntryShortId(entry)}
						{@const entryShortDate = entry?.updated_at ? formatShortFileDate(Number(entry.updated_at)) : ''}
						{@const entryLangSpec = !isDir
							? getCodexLanguageSpec(detectCodexLanguage({ path: entryName || entryPath, backendLang: entry?.lang, mime: entry?.mime }))
							: null}
						<div
							class="group flex items-center gap-1 rounded-md px-1.5 py-1 text-xs font-mono transition {selectedPath === entryPath
								? 'bg-sky-500/10 text-sky-600 dark:text-sky-400 font-semibold'
								: 'text-gray-700 dark:text-gray-300 hover:bg-gray-100 dark:hover:bg-gray-800'}"
						>
							{#if renamingEntryPath === entryPath}
								{#if isDir}
									<span class="text-xs flex-shrink-0">📁</span>
								{:else}
									<svg class="w-3.5 h-3.5 text-gray-400 flex-shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
										<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" />
										<polyline points="14 2 14 8 20 8" />
									</svg>
								{/if}
								<input
									type="text"
									bind:this={renameInputRef}
									bind:value={renamingDraftName}
									class="flex-1 min-w-0 bg-white dark:bg-gray-900 border border-sky-500 rounded px-1.5 py-0.5 text-xs font-mono text-gray-900 dark:text-gray-100 focus:outline-none"
									on:click|stopPropagation
									on:keydown={(e) => {
										if (e.key === 'Enter') {
											e.preventDefault();
											void commitInlineRename(entryPath, entryName, isDir);
										} else if (e.key === 'Escape') {
											e.preventDefault();
											cancelInlineRename();
										}
									}}
									on:blur={() => void commitInlineRename(entryPath, entryName, isDir)}
								/>
							{:else}
								<button
									type="button"
									class="flex-1 min-w-0 text-left flex items-center gap-1.5 truncate"
									on:click={() => (isDir ? navigateToDir(entryPath) : selectFile(entryPath))}
									title={selectedWorkspace === 'files'
										? `${entryName}${entryShortId ? ` [${entryShortId}]` : ''}${entryShortDate ? ` • ${entryShortDate}` : ''} (${entryPath})${entryLangSpec ? ` (${entryLangSpec.labelKey ? $i18n.t(entryLangSpec.labelKey) : entryLangSpec.label})` : ''}`
										: entryLangSpec
											? `${entryPath} (${entryLangSpec.labelKey ? $i18n.t(entryLangSpec.labelKey) : entryLangSpec.label})`
											: entryPath}
								>
									{#if isDir}
										<span class="text-xs flex-shrink-0">📁</span>
									{:else}
										<svg class="w-3.5 h-3.5 text-gray-400 flex-shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
											<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" />
											<polyline points="14 2 14 8 20 8" />
										</svg>
									{/if}
									<span class="truncate">{entryName || entryPath}</span>
									{#if isDuplicateFile && (entryShortId || entryShortDate)}
										<span class="text-[10px] text-gray-400 dark:text-gray-500 font-mono shrink-0 ml-1">
											{[entryShortId, entryShortDate].filter(Boolean).join(' · ')}
										</span>
									{/if}
								</button>
								{#if isWritable || canDeleteEntry(isDir)}
									<div
										class="flex items-center gap-0.5 shrink-0 transition-opacity {selectedPath === entryPath
											? 'opacity-100'
											: 'opacity-0 group-hover:opacity-100 focus-within:opacity-100'}"
									>
										{#if isWritable}
											<button
												type="button"
												title={$i18n.t('echo.codex.rename_action')}
												aria-label={$i18n.t('echo.codex.rename_action')}
												disabled={isMutating}
												on:click={(e) => void startInlineRename(entryPath, entryName, e)}
												class="p-1 rounded hover:bg-gray-200 dark:hover:bg-gray-700 text-gray-500 hover:text-sky-600 dark:text-gray-400 dark:hover:text-sky-400 disabled:opacity-40 transition"
											>
												<svg class="w-3.5 h-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
													<path d="M17 3a2.828 2.828 0 1 1 4 4L7.5 20.5 2 22l1.5-5.5L17 3z" />
												</svg>
											</button>
										{/if}
										{#if canDeleteEntry(isDir)}
											<button
												type="button"
												title={selectedWorkspace === 'files'
													? $i18n.t('echo.codex.detach_action')
													: $i18n.t('echo.common.delete')}
												aria-label={selectedWorkspace === 'files'
													? $i18n.t('echo.codex.detach_action')
													: $i18n.t('echo.common.delete')}
												disabled={isDeleting}
												on:click={(e) => void handleDeleteEntry(entryPath, isDir, e, entryName || entryPath)}
												class="p-1 rounded hover:bg-red-500/15 text-gray-500 hover:text-red-500 dark:text-gray-400 dark:hover:text-red-400 disabled:opacity-40 transition"
											>
												<svg class="w-3.5 h-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
													<polyline points="3 6 5 6 21 6" />
													<path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2" />
												</svg>
											</button>
										{/if}
									</div>
								{/if}
							{/if}
						</div>
					{/each}
				{/if}
			</div>
		</div>

		<!-- Poignée de redimensionnement -->
		<!-- svelte-ignore a11y_no_noninteractive_tabindex a11y_no_noninteractive_element_interactions -->
		<div
			role="separator"
			aria-orientation="vertical"
			aria-label={$i18n.t('echo.codex.resize_explorer_aria')}
			aria-valuemin={180}
			aria-valuemax={maxTreeWidth}
			aria-valuenow={Math.round(effectiveTreeWidth)}
			tabindex="0"
			class="w-1.5 shrink-0 cursor-col-resize hover:bg-sky-500/40 active:bg-sky-500/60 transition-colors {resizingTree
				? 'bg-sky-500/60'
				: 'bg-transparent'}"
			on:pointerdown={startTreeResize}
			on:pointermove={moveTreeResize}
			on:pointerup={endTreeResize}
			on:pointercancel={endTreeResize}
			on:lostpointercapture={endTreeResize}
			on:dblclick={resetTreeResize}
			on:keydown={handleResizerKeydown}
			title={$i18n.t('echo.codex.resize_explorer_title')}
		></div>
		{/if}

		<!-- Zone Principale (droite) -->
		<div class="flex-1 min-w-0 flex flex-col overflow-hidden bg-white dark:bg-gray-900">
			<!-- Barre d'actions fichier -->
			<div class="flex flex-wrap items-center justify-between gap-2 px-4 py-2 border-b border-gray-200 dark:border-gray-800 bg-gray-50/50 dark:bg-gray-850/50 shrink-0">
				<div class="flex items-center gap-2 min-w-0">
					{#if selectedPath}
						<span
							class="font-mono text-xs font-semibold text-gray-800 dark:text-gray-200 truncate"
							title={selectedPath}
						>
							{selectedDisplayName || selectedPath}
						</span>
						{#if selectedWorkspace === 'files' && selectedShortId}
							<span
								class="px-1.5 py-0.5 rounded bg-gray-200/70 dark:bg-gray-800 text-gray-500 dark:text-gray-400 text-[10px] font-mono shrink-0"
								title={selectedPath}
							>
								#{selectedShortId}
							</span>
						{/if}
						{#if isHistoryMode}
							<span
								class="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-amber-500/15 text-amber-700 dark:text-amber-300 border border-amber-500/30 text-[10px] font-semibold shrink-0"
								title={$i18n.t('echo.codex.archive_tooltip')}
							>
								{$i18n.t('echo.codex.archive_badge')}
							</span>
						{/if}
						{#if isDirty}
							<span
								class="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-amber-500/15 text-amber-600 dark:text-amber-300 text-[10px] font-semibold shrink-0"
								title={$i18n.t('echo.codex.unsaved_tooltip')}
							>
								● {$i18n.t('echo.codex.modified_badge')}
							</span>
						{/if}
						{#if selectedPath && !loadingFile}
							{#if isEditableTextLanguage && canEdit}
								<select
									aria-label={$i18n.t('echo.codex.document_language_aria')}
									value={activeLanguage}
									on:change={(e) => void handleLanguageChange(e.currentTarget.value)}
									class="text-[11px] bg-white dark:bg-gray-800 border border-gray-300 dark:border-gray-700 rounded px-1.5 py-0.5 font-mono text-gray-700 dark:text-gray-200 focus:outline-none focus:ring-1 focus:ring-sky-500 shrink-0"
								>
									{#if !SELECTABLE_CODEX_LANGUAGES.some((l) => l.id === activeLanguage)}
										<option value={activeLanguage}>
											{activeLangSpec.labelKey ? $i18n.t(activeLangSpec.labelKey) : activeLangSpec.label}
										</option>
									{/if}
									{#each SELECTABLE_CODEX_LANGUAGES as lang (lang.id)}
										<option value={lang.id}>{lang.labelKey ? $i18n.t(lang.labelKey) : lang.label}</option>
									{/each}
								</select>
							{:else}
								<span class="px-1.5 py-0.5 rounded bg-gray-200/80 dark:bg-gray-800 text-gray-600 dark:text-gray-300 text-[10px] font-mono shrink-0">
									{activeLangSpec.labelKey ? $i18n.t(activeLangSpec.labelKey) : activeLangSpec.label}
								</span>
							{/if}
						{/if}
					{:else}
						<span class="font-mono text-xs text-gray-400 dark:text-gray-500 truncate">
							{$i18n.t('echo.codex.no_file_selected')}
						</span>
					{/if}
				</div>

					<div class="flex flex-wrap items-center gap-1.5">
						{#if selectedPath && !loadingFile && canPreview}
							<div class="flex items-center bg-gray-200/80 dark:bg-gray-800 p-0.5 rounded text-[11px] font-medium mr-1">
								{#if !fileMeta?.is_binary}
									<button
										type="button"
										on:click={() => handleToggleViewMode('code')}
										class="px-2 py-0.5 rounded transition {viewMode === 'code' ? 'bg-white dark:bg-gray-700 shadow-xs text-gray-900 dark:text-white' : 'text-gray-500'}"
									>
										{$i18n.t('echo.codex.view_code')}
									</button>
								{/if}
								<button
									type="button"
									on:click={() => handleToggleViewMode('preview')}
									class="px-2 py-0.5 rounded transition {viewMode === 'preview' ? 'bg-white dark:bg-gray-700 shadow-xs text-gray-900 dark:text-white' : 'text-gray-500'}"
								>
									👁️ {$i18n.t('echo.codex.view_preview')}
								</button>
							</div>
						{/if}

						<div class="inline-flex items-center gap-0.5 p-0.5 rounded-lg bg-gray-100 dark:bg-gray-800 border border-gray-200/80 dark:border-gray-700/80">
							{#if isWritable}
								<button
									type="button"
									disabled={isMutating || isUploading}
									on:click={() => fileUploadInput?.click()}
									title={$i18n.t('echo.codex.import_tooltip')}
									aria-label={$i18n.t('echo.codex.import_aria')}
									class="p-1.5 rounded-md text-gray-600 dark:text-gray-300 hover:bg-white dark:hover:bg-gray-700 hover:text-gray-900 dark:hover:text-white disabled:opacity-40 disabled:pointer-events-none transition"
								>
									{#if isUploading}
										<EchoSpinner className="w-3.5 h-3.5 text-sky-500" />
									{:else}
										<svg class="w-3.5 h-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
											<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
											<polyline points="17 8 12 3 7 8" />
											<line x1="12" y1="3" x2="12" y2="15" />
										</svg>
									{/if}
								</button>
							{/if}

							<button
								type="button"
								disabled={!selectedPath || loadingFile}
								on:click={handleDownload}
								title={!selectedPath
									? $i18n.t('echo.codex.export_no_file')
									: isDirty
										? $i18n.t('echo.codex.export_dirty')
										: $i18n.t('echo.codex.export_clean')}
								aria-label={$i18n.t('echo.codex.export_file_aria')}
								class="p-1.5 rounded-md text-gray-600 dark:text-gray-300 hover:bg-white dark:hover:bg-gray-700 hover:text-gray-900 dark:hover:text-white disabled:opacity-40 disabled:pointer-events-none transition"
							>
								<svg class="w-3.5 h-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
									<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
									<polyline points="7 10 12 15 17 10" />
									<line x1="12" y1="15" x2="12" y2="3" />
								</svg>
							</button>

							<button
								type="button"
								disabled={!canCopy}
								on:mousedown|preventDefault
								on:click={handleCopy}
								title={copyButtonTitle}
								aria-label={copyButtonTitle}
								class="p-1.5 rounded-md disabled:opacity-40 disabled:pointer-events-none transition {copySuccess ? 'text-emerald-600 dark:text-emerald-400 bg-emerald-500/10' : activeSelectionLength > 0 ? 'text-sky-600 dark:text-sky-400 bg-sky-500/15 ring-1 ring-inset ring-sky-500/30' : 'text-gray-600 dark:text-gray-300 hover:bg-white dark:hover:bg-gray-700 hover:text-sky-600 dark:hover:text-sky-400'}"
							>
								{#if copySuccess}
									<svg class="w-3.5 h-3.5 text-emerald-500" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round">
										<polyline points="20 6 9 17 4 12" />
									</svg>
								{:else}
									<svg class="w-3.5 h-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
										<rect x="9" y="9" width="13" height="13" rx="2" ry="2" />
										<path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1" />
									</svg>
								{/if}
							</button>

							<button
								type="button"
								disabled={!canPrint}
								on:click={handlePrint}
								title={selectedPath ? $i18n.t('echo.codex.print_tooltip') : $i18n.t('echo.codex.print_no_file')}
								aria-label={$i18n.t('echo.codex.print_aria')}
								class="p-1.5 rounded-md text-gray-600 dark:text-gray-300 hover:bg-white dark:hover:bg-gray-700 hover:text-gray-900 dark:hover:text-white disabled:opacity-40 disabled:pointer-events-none transition"
							>
								<svg class="w-3.5 h-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
									<polyline points="6 9 6 2 18 2 18 9" />
									<path d="M6 18H4a2 2 0 0 1-2-2v-5a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2v5a2 2 0 0 1-2 2h-2" />
									<rect x="6" y="14" width="12" height="8" />
								</svg>
							</button>
						</div>

						{#if canEdit && selectedPath && !loadingFile && !fileMeta?.is_binary}
							<button
								type="button"
								class="px-3 py-1 rounded bg-sky-500 hover:bg-sky-600 text-white text-xs font-medium shadow-sm transition"
								on:click={handleSave}
								disabled={isSaving}
							>
								{isSaving
									? $i18n.t('echo.codex.saving')
									: currentWsObj.versioned
										? $i18n.t('echo.codex.save_commit_btn')
										: $i18n.t('echo.common.save')}
							</button>
						{/if}
					</div>
				</div>

				{#if !selectedPath}
					<div class="flex-1 flex flex-col items-center justify-center text-gray-400 text-xs">
						<svg class="w-12 h-12 mb-2 opacity-30" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5">
							<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" />
							<polyline points="14 2 14 8 20 8" />
						</svg>
						{$i18n.t('echo.codex.select_file_hint')}
					</div>
				{:else if loadingFile}
					<div class="flex-1 flex items-center justify-center">
						<EchoSpinner className="w-6 h-6 text-sky-500" />
					</div>
				{:else}
					{#if canEdit && currentWsObj.versioned && !fileMeta?.is_binary && viewMode === 'code'}
						<div class="px-4 py-1.5 border-b border-gray-100 dark:border-gray-800 bg-gray-50/20">
							<input
								type="text"
								class="w-full text-xs font-mono bg-transparent border-none focus:outline-none text-gray-600 dark:text-gray-400 placeholder-gray-400"
								placeholder={$i18n.t('echo.codex.commit_msg_placeholder', { path: selectedPath })}
								bind:value={commitMessage}
							/>
						</div>
					{/if}

					<!-- Zone d'édition / visualisation -->
					<div
						bind:this={editorViewportRef}
						class="flex-1 p-2 overflow-hidden flex flex-col {isHistoryMode
							? 'border-2 border-amber-400/70 dark:border-amber-600/70 bg-amber-50/20 dark:bg-amber-950/15 rounded-lg m-1'
							: ''}"
					>
						{#if viewMode === 'preview' && canPreview}
							{#if previewCaps.kind === 'image'}
								<div class="flex-1 flex items-center justify-center bg-gray-950/90 rounded-lg p-4 overflow-auto">
									{#if previewBlobUrl}
										<img src={previewBlobUrl} alt={selectedPath} class="max-w-full max-h-full object-contain rounded shadow-lg" />
									{:else}
										<EchoSpinner className="w-6 h-6 text-sky-400" />
									{/if}
								</div>
							{:else if previewCaps.kind === 'pdf'}
								<div class="flex-1 flex flex-col rounded-lg border border-gray-200 dark:border-gray-800 overflow-hidden bg-gray-900">
									{#if previewBlobUrl}
										<iframe bind:this={pdfIframeRef} title={selectedPath} src={previewBlobUrl} class="w-full h-full border-0"></iframe>
									{:else}
										<div class="flex-1 flex items-center justify-center">
											<EchoSpinner className="w-6 h-6 text-sky-400" />
										</div>
									{/if}
								</div>
							{:else if previewCaps.kind === 'audio'}
								<div class="flex-1 flex flex-col items-center justify-center gap-3 bg-gray-50 dark:bg-gray-950 rounded-lg border border-gray-200 dark:border-gray-800 p-6">
									<span class="font-mono text-xs text-gray-500">{selectedPath}</span>
									{#if previewBlobUrl}
										<audio controls src={previewBlobUrl} class="w-full max-w-md"></audio>
									{:else}
										<EchoSpinner className="w-6 h-6 text-sky-400" />
									{/if}
								</div>
							{:else if previewCaps.kind === 'video'}
								<div class="flex-1 flex items-center justify-center bg-gray-950 rounded-lg p-4 overflow-auto">
									{#if previewBlobUrl}
										<!-- svelte-ignore a11y_media_has_caption -->
										<video controls src={previewBlobUrl} class="max-w-full max-h-full rounded shadow-lg"></video>
									{:else}
										<EchoSpinner className="w-6 h-6 text-sky-400" />
									{/if}
								</div>
							{:else if previewCaps.kind === 'markdown'}
								<div bind:this={previewContainerRef} class="flex-1 overflow-y-auto p-4 prose prose-sm dark:prose-invert max-w-none bg-white dark:bg-gray-950 rounded-lg border border-gray-200 dark:border-gray-800">
									{#if $echoHostComponents.Markdown}<svelte:component this={$echoHostComponents.Markdown} id={`codex-${selectedPath}`} content={fileContent} readOnlyTasks={!canEdit} />{/if}
								</div>
							{:else if previewCaps.kind === 'office'}
								<div class="flex-1 flex flex-col gap-2 min-h-0">
									<div class="flex flex-wrap items-center justify-between gap-2 px-3 py-2 rounded-lg bg-gray-50 dark:bg-gray-900 border border-gray-200 dark:border-gray-800 text-xs shrink-0">
										<div class="flex flex-wrap items-center gap-2 min-w-0">
											<span class="px-2 py-0.5 rounded bg-sky-500/10 text-sky-700 dark:text-sky-300 border border-sky-500/20 font-medium">
												{activeLangSpec.labelKey ? $i18n.t(activeLangSpec.labelKey) : activeLangSpec.label}
											</span>
											{#if fileMeta?.size_bytes !== undefined}
												<span class="font-mono text-[11px] text-gray-500 dark:text-gray-400">
													{$i18n.t('echo.codex.bytes_count', { count: fileMeta.size_bytes })}
												</span>
											{/if}
											<span class="text-[11px] text-gray-500 dark:text-gray-400">
												{$i18n.t('echo.codex.office_preview_notice')}
											</span>
										</div>
										<button
											type="button"
											on:click={handleDownload}
											class="px-2.5 py-1 rounded-md bg-white dark:bg-gray-800 hover:bg-gray-100 dark:hover:bg-gray-700 text-gray-700 dark:text-gray-200 border border-gray-300 dark:border-gray-700 font-medium transition shrink-0"
										>
											{$i18n.t('echo.codex.office_download_btn')}
										</button>
									</div>

									{#if officePreviewTruncated}
										<div class="px-3 py-1.5 rounded-lg bg-amber-50 dark:bg-amber-950/30 border border-amber-200 dark:border-amber-800/60 text-[11px] text-amber-800 dark:text-amber-300 shrink-0">
											{$i18n.t('echo.codex.office_preview_truncated')}
										</div>
									{/if}

									{#if officePreviewLoading}
										<div class="flex-1 flex flex-col items-center justify-center gap-2 bg-white dark:bg-gray-950 rounded-lg border border-gray-200 dark:border-gray-800 text-xs text-gray-500 dark:text-gray-400">
											<EchoSpinner className="w-5 h-5 text-sky-500" />
											<span>{$i18n.t('echo.codex.office_preview_loading')}</span>
										</div>
									{:else if officePreviewError}
										<div class="flex-1 flex items-center justify-center p-4 bg-white dark:bg-gray-950 rounded-lg border border-red-200 dark:border-red-900/50 text-xs text-red-600 dark:text-red-400">
											{$i18n.t('echo.codex.office_preview_error', { message: officePreviewError })}
										</div>
									{:else if officePreviewMarkdown}
										<div bind:this={previewContainerRef} class="flex-1 overflow-y-auto p-4 prose prose-sm dark:prose-invert max-w-none bg-white dark:bg-gray-950 rounded-lg border border-gray-200 dark:border-gray-800">
											{#if $echoHostComponents.Markdown}<svelte:component this={$echoHostComponents.Markdown} id={`codex-office-${selectedPath}`} content={officePreviewMarkdown} readOnlyTasks={true} />{/if}
										</div>
									{:else}
										<div class="flex-1 flex items-center justify-center p-4 bg-white dark:bg-gray-950 rounded-lg border border-gray-200 dark:border-gray-800 text-xs text-gray-400">
											{$i18n.t('echo.codex.office_preview_empty')}
										</div>
									{/if}
								</div>
							{:else if previewCaps.kind === 'svg'}
								<iframe
									title={selectedPath}
									sandbox=""
									srcdoc={`<!DOCTYPE html><html><body style="margin:0;display:flex;align-items:center;justify-content:center;min-height:100vh;background:#111827;">${fileContent}</body></html>`}
									class="w-full h-full border border-gray-200 dark:border-gray-800 rounded-lg bg-gray-900"
								></iframe>
							{:else if previewCaps.kind === 'html'}
								<iframe
									bind:this={htmlIframeRef}
									title={selectedPath}
									sandbox="allow-scripts allow-modals"
									srcdoc={buildHtmlPreviewSrcdoc(fileContent)}
									class="w-full h-full border border-gray-200 dark:border-gray-800 rounded-lg bg-white"
								></iframe>
							{:else if previewCaps.kind === 'csv'}
								<div bind:this={previewContainerRef} class="flex-1 overflow-auto bg-white dark:bg-gray-950 rounded-lg border border-gray-200 dark:border-gray-800">
									{#if csvRows.length === 0}
										<div class="p-4 text-xs text-gray-400">{$i18n.t('echo.codex.empty_table')}</div>
									{:else}
										<table class="table-auto w-full border-collapse text-xs">
											<thead class="bg-gray-100 dark:bg-gray-900 sticky top-0">
												<tr>
													{#each csvRows[0] as header}
														<th class="px-3 py-1.5 text-left font-semibold border-b border-r border-gray-200 dark:border-gray-800 text-gray-700 dark:text-gray-200 whitespace-nowrap">
															{header}
														</th>
													{/each}
												</tr>
											</thead>
											<tbody>
												{#each csvRows.slice(1) as row}
													<tr class="hover:bg-gray-50 dark:hover:bg-gray-900/50">
														{#each row as cell}
															<td class="px-3 py-1 border-b border-r border-gray-100 dark:border-gray-800/70 font-mono text-gray-700 dark:text-gray-300 whitespace-nowrap">
																{cell}
															</td>
														{/each}
													</tr>
												{/each}
											</tbody>
										</table>
									{/if}
								</div>
							{/if}
						{:else if fileMeta?.is_binary}
							<div class="flex-1 flex flex-col p-4 overflow-auto space-y-3 bg-gray-50 dark:bg-gray-950 rounded-lg border border-gray-200 dark:border-gray-800">
								<div class="flex items-center justify-between text-xs text-gray-600 dark:text-gray-300">
									<span class="font-semibold">
										{$i18n.t('echo.codex.binary_file_label', {
											mime: fileMeta.mime || 'application/octet-stream'
										})}
									</span>
									{#if fileMeta.size_bytes !== undefined}
										<span class="font-mono text-[11px] text-gray-400">
											{$i18n.t('echo.codex.bytes_count', { count: fileMeta.size_bytes })}
										</span>
									{/if}
								</div>
								{#if fileMeta.hex_preview}
									<pre class="flex-1 overflow-auto p-3 font-mono text-[11px] leading-relaxed bg-gray-900 text-emerald-300 rounded-lg border border-gray-800">{fileMeta.hex_preview}</pre>
								{:else}
									<div class="text-xs text-gray-400">
										{$i18n.t('echo.codex.binary_no_hex')}
									</div>
								{/if}
							</div>
						{:else if aiPendingContent !== null}
							<div class="flex-1 flex flex-col overflow-hidden rounded-lg border border-sky-500/40 bg-gray-950">
								<div class="flex flex-wrap items-center justify-between gap-2 px-3 py-2 bg-gray-900 border-b border-gray-800 text-xs shrink-0">
									<div class="flex items-center gap-2 min-w-0">
										<span class="font-semibold text-sky-400">✨ {$i18n.t('echo.codex.ai_proposal_title')}</span>
										{#if aiUsedModel}
											{@const usedModelInfo = AI_MODELS.find((m) => m.id === aiUsedModel)}
											<span class="px-1.5 py-0.5 rounded bg-sky-500/15 text-sky-300 font-mono text-[10px]">
												{usedModelInfo ? $i18n.t(usedModelInfo.labelKey) : aiUsedModel}
											</span>
										{/if}
										{#if aiLastInstruction}
											<span class="text-gray-400 truncate max-w-[260px]" title={aiLastInstruction}>
												« {aiLastInstruction} »
											</span>
										{/if}
									</div>
									<div class="flex flex-wrap items-center gap-1.5">
										<div class="flex items-center bg-gray-800 p-0.5 rounded text-[11px] mr-1">
											<button
												type="button"
												on:click={() => (aiDiffViewMode = 'diff')}
												class="px-2 py-0.5 rounded transition {aiDiffViewMode === 'diff'
													? 'bg-gray-700 text-white'
													: 'text-gray-400 hover:text-gray-200'}"
											>
												{$i18n.t('echo.codex.ai_diff_tab')}
											</button>
											<button
												type="button"
												on:click={() => (aiDiffViewMode = 'full')}
												class="px-2 py-0.5 rounded transition {aiDiffViewMode === 'full'
													? 'bg-gray-700 text-white'
													: 'text-gray-400 hover:text-gray-200'}"
											>
												{$i18n.t('echo.codex.ai_full_tab')}
											</button>
										</div>
										<button
											type="button"
											on:click={() => void acceptAiDiffAndSave()}
											disabled={isSaving}
											class="px-2.5 py-1 rounded bg-emerald-600 hover:bg-emerald-500 text-white text-xs font-semibold transition"
										>
											✅ {currentWsObj.versioned
												? $i18n.t('echo.codex.ai_accept_commit')
												: $i18n.t('echo.codex.ai_accept_save')}
										</button>
										<button
											type="button"
											on:click={applyAiDiffToEditor}
											disabled={isSaving}
											class="px-2.5 py-1 rounded bg-sky-600 hover:bg-sky-500 text-white text-xs font-medium transition"
										>
											✏️ {$i18n.t('echo.codex.ai_apply_editor')}
										</button>
										<button
											type="button"
											on:click={rejectAiDiff}
											disabled={isSaving}
											class="px-2.5 py-1 rounded bg-rose-600/80 hover:bg-rose-600 text-white text-xs font-medium transition"
										>
											❌ {$i18n.t('echo.codex.ai_reject')}
										</button>
									</div>
								</div>

								{#if aiDiffViewMode === 'diff'}
									<div class="flex-1 overflow-auto p-2 font-mono text-xs leading-relaxed">
										{#each aiDiffLines as line}
											<div
												class="flex items-start px-2 whitespace-pre-wrap break-all {line.type === 'add'
													? 'bg-emerald-950/45 text-emerald-300'
													: line.type === 'del'
														? 'bg-rose-950/45 text-rose-300'
														: 'text-gray-400'}"
											>
												<span class="inline-block w-10 pr-1.5 text-right select-none opacity-50 shrink-0">{line.oldLine ?? ''}</span>
												<span class="inline-block w-10 pr-2 text-right select-none opacity-50 shrink-0">{line.newLine ?? ''}</span>
												<span class="inline-block w-4 select-none opacity-70 shrink-0">{line.type === 'add' ? '+' : line.type === 'del' ? '-' : ' '}</span>
												<span class="flex-1 min-w-0">{line.text}</span>
											</div>
										{/each}
									</div>
								{:else}
									<div class="flex-1 min-h-0 overflow-hidden">
										<EchoCodexEditor
											value={aiPendingContent}
											filePath={selectedPath}
											language={activeLanguage}
											readOnly={true}
											wordWrap={editorWordWrap}
											ariaLabel={$i18n.t('echo.codex.ai_preview_aria')}
										/>
									</div>
								{/if}
							</div>
						{:else}
							<div class="flex-1 min-h-0 flex flex-col overflow-hidden">
								<div class="flex-1 min-h-0 overflow-hidden rounded-lg border border-gray-200 dark:border-gray-800">
									<EchoCodexEditor
										bind:this={codexEditorRef}
										bind:value={fileContent}
										filePath={selectedPath}
										language={activeLanguage}
										readOnly={!canEdit}
										wordWrap={editorWordWrap}
										gitBaseContent={isHistoryMode ? null : savedFileContent}
										onSave={handleSave}
										onSelectionChange={(sel) => (editorSelection = sel)}
										onCursorChange={(info) => (cursorInfo = info)}
									/>
								</div>
								<div class="px-2.5 py-1 text-[11px] font-mono text-gray-500 dark:text-gray-400 flex items-center justify-between gap-2 shrink-0">
									<div class="flex items-center gap-2 truncate">
										<span>{$i18n.t('echo.codex.status_line_col', { line: cursorInfo.line, col: cursorInfo.col })}</span>
										<span>·</span>
										<span>
											{cursorInfo.lineCount > 1
												? $i18n.t('echo.codex.status_lines_plural', { count: cursorInfo.lineCount })
												: $i18n.t('echo.codex.status_lines_singular', { count: cursorInfo.lineCount })}
										</span>
										{#if cursorInfo.selectionChars > 0}
											<span>·</span>
											<span>
												{$i18n.t('echo.codex.status_selection', {
													chars: cursorInfo.selectionChars,
													lines: cursorInfo.selectionLines
												})}
											</span>
										{/if}
									</div>
									<div class="flex items-center gap-2 shrink-0">
										<span>{activeLangSpec.labelKey ? $i18n.t(activeLangSpec.labelKey) : activeLangSpec.label}</span>
										<button
											type="button"
											on:click={() => (editorWordWrap = !editorWordWrap)}
											class="px-1.5 py-0.5 rounded border border-gray-300 dark:border-gray-700 hover:bg-gray-100 dark:hover:bg-gray-800 transition {editorWordWrap ? 'text-sky-600 dark:text-sky-400 border-sky-500/40' : ''}"
											title={$i18n.t('echo.codex.word_wrap_tooltip')}
										>
											{$i18n.t('echo.codex.word_wrap_btn')}
										</button>
									</div>
								</div>
							</div>
						{/if}
					</div>

					{#if canEdit && !fileMeta?.is_binary && viewMode === 'code' && selectedPath && aiPendingContent === null}
						<div class="px-3 py-2 border-t border-gray-200 dark:border-gray-800 bg-gray-50/80 dark:bg-gray-900/90 space-y-1.5 shrink-0">
							<!-- Quick Actions -->
							<div class="flex flex-wrap items-center gap-1">
								{#each QUICK_ACTIONS as qa}
									<button
										type="button"
										disabled={isAiEditing}
										on:click={() => void handleAiEdit(qa.id, $i18n.t(qa.labelKey))}
										class="px-2 py-0.5 rounded border border-gray-300 dark:border-gray-700 bg-white dark:bg-gray-800 hover:bg-sky-500/10 hover:border-sky-500/40 text-[11px] text-gray-700 dark:text-gray-300 disabled:opacity-50 transition"
									>
										{qa.icon} {$i18n.t(qa.labelKey)}
									</button>
								{/each}
							</div>

							<!-- Barre d'instruction IA one-shot -->
							<div class="flex flex-wrap items-center gap-1.5">
								<select
									bind:value={aiModel}
									disabled={isAiEditing}
									title={$i18n.t('echo.codex.ai_model_tooltip')}
									class="text-xs bg-white dark:bg-gray-800 border border-gray-300 dark:border-gray-700 rounded-md px-2 py-1 text-gray-700 dark:text-gray-200 focus:outline-none focus:ring-1 focus:ring-sky-500"
								>
									{#each AI_MODELS as m}
										<option value={m.id}>{$i18n.t(m.labelKey)}</option>
									{/each}
								</select>

								{#if editorSelection}
									<span class="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-sky-500/15 text-sky-600 dark:text-sky-300 text-[11px] font-medium shrink-0">
										{$i18n.t('echo.codex.ai_selection_badge', { count: editorSelection.length })}
										<button
											type="button"
											on:click={() => (editorSelection = '')}
											class="hover:text-sky-800 dark:hover:text-white font-bold leading-none"
											title={$i18n.t('echo.codex.ai_clear_selection_tooltip')}
										>
											×
										</button>
									</span>
								{:else}
									<span class="px-2 py-0.5 rounded bg-gray-200/70 dark:bg-gray-800 text-gray-500 dark:text-gray-400 text-[11px] shrink-0">
										{$i18n.t('echo.codex.ai_whole_file_badge')}
									</span>
								{/if}

								<input
									type="text"
									bind:value={aiInstruction}
									disabled={isAiEditing}
									placeholder={$i18n.t('echo.codex.ai_instruction_placeholder')}
									class="flex-1 min-w-[180px] text-xs bg-white dark:bg-gray-800 border border-gray-300 dark:border-gray-700 rounded-md px-2.5 py-1 text-gray-800 dark:text-gray-100 placeholder-gray-400 focus:outline-none focus:ring-1 focus:ring-sky-500"
									on:keydown={(e) => {
										if (e.key === 'Enter' && !e.shiftKey) {
											e.preventDefault();
											void handleAiEdit();
										}
									}}
								/>

								<button
									type="button"
									disabled={isAiEditing || !aiInstruction.trim()}
									on:click={() => void handleAiEdit()}
									class="inline-flex items-center gap-1.5 px-3 py-1 rounded-md bg-sky-500 hover:bg-sky-600 disabled:opacity-50 text-white text-xs font-semibold transition shrink-0"
								>
									{#if isAiEditing}
										<EchoSpinner className="w-3.5 h-3.5" />
										<span>{$i18n.t('echo.codex.ai_editing')}</span>
									{:else}
										<span>✨ {$i18n.t('echo.codex.ai_edit_btn')}</span>
									{/if}
								</button>
							</div>
						</div>
					{/if}
				{/if}
			{#if selectedPath && !loadingFile && currentWsObj.versioned}
				<div
					class="flex items-center justify-between gap-2 px-3 py-1.5 border-t text-xs shrink-0 {isHistoryMode
						? 'bg-amber-50/80 dark:bg-amber-950/30 border-amber-300/80 dark:border-amber-700/70 text-amber-900 dark:text-amber-200'
						: 'bg-gray-50/80 dark:bg-gray-900 border-gray-200 dark:border-gray-800 text-gray-600 dark:text-gray-300'}"
				>
					<div class="flex items-center gap-1.5 min-w-0 flex-1">
						<button
							type="button"
							on:click={() => void stepVersion(-1)}
							disabled={versionIdx <= 0 || loadingFile}
							title={$i18n.t('echo.codex.prev_version')}
							aria-label={$i18n.t('echo.codex.prev_version')}
							class="px-2 py-0.5 rounded border border-gray-300 dark:border-gray-700 bg-white dark:bg-gray-800 hover:bg-gray-100 dark:hover:bg-gray-700 disabled:opacity-40 disabled:pointer-events-none transition shrink-0"
						>
							◀
						</button>
						<span
							class="font-mono text-[11px] truncate min-w-0"
							title={activeVersionEntry?.timestamp
								? new Date(activeVersionEntry.timestamp * 1000).toLocaleString($i18n.language || undefined)
								: activeVersionEntry?.message || ''}
						>
							{#if activeVersionEntry}
								({versionIdx + 1}/{versions.length}) · {activeVersionEntry.hash.slice(0, 7)} "{activeVersionEntry.message}"
							{:else if viewingCommit}
								{$i18n.t('echo.codex.archive_commit_label', { commit: viewingCommit.slice(0, 7) })}
							{:else}
								{$i18n.t('echo.codex.no_commit')}
							{/if}
						</span>
						<button
							type="button"
							on:click={() => void stepVersion(1)}
							disabled={versionIdx < 0 || versionIdx >= versions.length - 1 || loadingFile}
							title={$i18n.t('echo.codex.next_version')}
							aria-label={$i18n.t('echo.codex.next_version')}
							class="px-2 py-0.5 rounded border border-gray-300 dark:border-gray-700 bg-white dark:bg-gray-800 hover:bg-gray-100 dark:hover:bg-gray-700 disabled:opacity-40 disabled:pointer-events-none transition shrink-0"
						>
							▶
						</button>
					</div>
					{#if isHistoryMode}
						<div class="flex items-center gap-1.5 shrink-0">
							<button
								type="button"
								on:click={returnToPresent}
								disabled={loadingFile}
								class="px-2.5 py-0.5 rounded bg-sky-500 hover:bg-sky-600 disabled:opacity-40 text-white font-medium transition"
							>
								{$i18n.t('echo.codex.return_to_present')}
							</button>
							{#if isWritable}
								<button
									type="button"
									on:click={() => void handleRestore(viewingCommit)}
									disabled={isMutating}
									class="px-2.5 py-0.5 rounded bg-amber-600 hover:bg-amber-700 disabled:opacity-40 text-white font-medium transition"
								>
									{$i18n.t('echo.codex.restore_btn')}
								</button>
							{/if}
						</div>
					{/if}
				</div>
			{/if}
		</div>
	</div>

	<EchoConfirmDialog
		bind:show={confirmDialog.show}
		title={confirmDialog.title}
		message={confirmDialog.message}
		confirmLabel={confirmDialog.confirmLabel}
		cancelLabel={$i18n.t('echo.common.cancel')}
		on:confirm={runConfirmedAction}
		on:cancel={() => (confirmDialog.onConfirm = null)}
	>
		<div class="text-sm text-gray-500 dark:text-gray-400 flex-1">
			<p>{confirmDialog.message}</p>
			{#if confirmDialog.input}
				<input
					bind:this={promptInputRef}
					bind:value={confirmDialog.inputValue}
					type="text"
					aria-label={confirmDialog.message}
					placeholder={confirmDialog.inputPlaceholder}
					class="w-full mt-2.5 rounded-lg px-3 py-2 text-sm font-mono bg-gray-100 dark:bg-gray-900 text-gray-900 dark:text-gray-100 border border-gray-300 dark:border-gray-700 outline-none focus:border-sky-500"
				/>
			{/if}
		</div>
	</EchoConfirmDialog>
</div>
