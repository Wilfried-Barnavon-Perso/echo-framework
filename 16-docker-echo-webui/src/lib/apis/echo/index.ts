// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
import { get } from 'svelte/store';
import { WEBUI_BASE_URL } from '$lib/constants';
import i18n from '$lib/i18n';
import type { EchoCognitionSnapshot } from '$lib/stores/echo';

export const ECHO_API_BASE_URL = `${WEBUI_BASE_URL}/echo/v1`;

export const buildEchoWsUrl = (path: string): string => {
	const normalizedPath = path.startsWith('/') ? path : `/${path}`;
	if (ECHO_API_BASE_URL.startsWith('https://')) {
		return `wss://${ECHO_API_BASE_URL.slice('https://'.length)}${normalizedPath}`;
	}
	if (ECHO_API_BASE_URL.startsWith('http://')) {
		return `ws://${ECHO_API_BASE_URL.slice('http://'.length)}${normalizedPath}`;
	}
	const protocol =
		typeof window !== 'undefined' && window.location.protocol === 'https:' ? 'wss:' : 'ws:';
	const host = typeof window !== 'undefined' ? window.location.host : 'localhost:3000';
	const prefix = ECHO_API_BASE_URL.startsWith('/') ? ECHO_API_BASE_URL : `/${ECHO_API_BASE_URL}`;
	return `${protocol}//${host}${prefix}${normalizedPath}`;
};

export const getEchoToken = (): string =>
	typeof localStorage !== 'undefined' ? (localStorage.token ?? '') : '';

export const getEchoAcceptLanguage = (): string => {
	try {
		if (typeof localStorage !== 'undefined') {
			const stored = localStorage.getItem('locale');
			if (stored && stored.trim()) return stored.trim();
		}
	} catch {
		// Ignorer l'accès bloqué à localStorage
	}
	if (typeof navigator !== 'undefined' && navigator.language) {
		return navigator.language;
	}
	return '';
};

const buildEchoHeaders = (token: string, body?: BodyInit | null, extra?: HeadersInit): Headers => {
	const headers = new Headers(extra);
	if (!headers.has('Accept')) {
		headers.set('Accept', 'application/json');
	}
	const acceptLang = getEchoAcceptLanguage();
	if (acceptLang && !headers.has('Accept-Language')) {
		headers.set('Accept-Language', acceptLang);
	}
	if (!(body instanceof FormData) && !headers.has('Content-Type')) {
		headers.set('Content-Type', 'application/json');
	}
	if (token && !headers.has('authorization')) {
		headers.set('authorization', `Bearer ${token}`);
	}
	return headers;
};

export const extractEchoErrorMessage = async (res: Response, defaultError: string): Promise<string> => {
	try {
		const err = await res.json();
		if (err && typeof err === 'object') {
			return err.detail || err.error || err.message || defaultError;
		}
	} catch {
		// Ignorer les réponses non-JSON
	}
	return defaultError;
};

export async function echoRequestJson<T>(
	path: string,
	token: string,
	init: RequestInit = {},
	defaultError?: string
): Promise<T> {
	const fallbackError = defaultError || get(i18n).t('echo.api.default_error');
	const res = await fetch(`${ECHO_API_BASE_URL}${path}`, {
		...init,
		credentials: init.credentials ?? 'include',
		headers: buildEchoHeaders(token, init.body, init.headers)
	});

	if (!res.ok) {
		throw new Error(await extractEchoErrorMessage(res, fallbackError));
	}
	return res.json();
}

export const echoFetchBlob = async (
	path: string,
	token: string,
	signal?: AbortSignal
): Promise<Blob> => {
	const url = path.startsWith('http://') || path.startsWith('https://') || path.startsWith(ECHO_API_BASE_URL)
		? path
		: `${ECHO_API_BASE_URL}${path}`;
	const headers = new Headers();
	if (token) {
		headers.set('Authorization', `Bearer ${token}`);
	}
	const acceptLang = getEchoAcceptLanguage();
	if (acceptLang) {
		headers.set('Accept-Language', acceptLang);
	}
	const res = await fetch(url, {
		method: 'GET',
		credentials: 'include',
		headers,
		signal
	});

	if (!res.ok) {
		throw new Error(await extractEchoErrorMessage(res, `HTTP ${res.status}`));
	}
	return res.blob();
};

export interface EchoSkillItem {
	id: string;
	name: string;
	description: string;
	instructions?: string;
	content?: string;
	user_id?: string;
	is_active?: boolean;
	write_access?: boolean;
}

export interface EchoMetaArtifactItem {
	id: string;
	memory_id: string;
	summary: string;
	artifact_name: string;
	memory_importance: number;
	importance_label?: string;
	tags: string[];
	timestamp: number;
	user_id?: string;
}

export interface EchoMetaArtifactsResponse {
	items: EchoMetaArtifactItem[];
	total: number;
	counts: {
		pacp: number;
		prac: number;
		styles: number;
		axioms: number;
	};
}

// ============================================================================
// SKILLS ECHO (/echo/v1/skills)
// ============================================================================

export const listEchoSkills = async (token: string): Promise<EchoSkillItem[]> =>
	echoRequestJson<EchoSkillItem[]>('/skills/', token, { method: 'GET' }, get(i18n).t('echo.api.skills_list_error'));

export const getEchoSkill = async (token: string, skillId: string): Promise<EchoSkillItem> =>
	echoRequestJson<EchoSkillItem>(
		`/skills/${encodeURIComponent(skillId)}`,
		token,
		{ method: 'GET' },
		get(i18n).t('echo.api.skill_not_found')
	);

export const saveEchoSkill = async (
	token: string,
	skillId: string,
	payload: { name: string; description: string; instructions: string }
): Promise<EchoSkillItem> =>
	echoRequestJson<EchoSkillItem>(
		`/skills/${encodeURIComponent(skillId)}`,
		token,
		{ method: 'PUT', body: JSON.stringify(payload) },
		get(i18n).t('echo.api.skill_save_error')
	);

export const deleteEchoSkill = async (
	token: string,
	skillId: string
): Promise<{ deleted: boolean; id: string }> =>
	echoRequestJson<{ deleted: boolean; id: string }>(
		`/skills/${encodeURIComponent(skillId)}`,
		token,
		{ method: 'DELETE' },
		get(i18n).t('echo.api.skill_delete_error')
	);

// ============================================================================
// MÉTA-ARTÉFACTS QDRANT (/echo/v1/meta-artifacts)
// ============================================================================

export const listEchoMetaArtifacts = async (
	token: string,
	params?: { artifact_name?: string; importance?: number; tag?: string; q?: string }
): Promise<EchoMetaArtifactsResponse> => {
	const searchParams = new URLSearchParams();
	if (params?.artifact_name) searchParams.append('artifact_name', params.artifact_name);
	if (params?.importance !== undefined && params?.importance !== null) {
		searchParams.append('importance', params.importance.toString());
	}
	if (params?.tag) searchParams.append('tag', params.tag);
	if (params?.q) searchParams.append('q', params.q);

	return echoRequestJson<EchoMetaArtifactsResponse>(
		`/meta-artifacts/?${searchParams.toString()}`,
		token,
		{ method: 'GET' },
		get(i18n).t('echo.api.meta_artifacts_list_error')
	);
};

export const createEchoMetaArtifact = async (
	token: string,
	payload: {
		memory_id?: string;
		summary: string;
		artifact_name: string;
		memory_importance: number;
		tags: string[];
	}
): Promise<EchoMetaArtifactItem> =>
	echoRequestJson<EchoMetaArtifactItem>(
		'/meta-artifacts/',
		token,
		{ method: 'POST', body: JSON.stringify(payload) },
		get(i18n).t('echo.api.meta_artifact_create_error')
	);

export const updateEchoMetaArtifact = async (
	token: string,
	memoryId: string,
	payload: {
		summary?: string;
		artifact_name?: string;
		memory_importance?: number;
		tags?: string[];
	}
): Promise<EchoMetaArtifactItem> =>
	echoRequestJson<EchoMetaArtifactItem>(
		`/meta-artifacts/${encodeURIComponent(memoryId)}`,
		token,
		{ method: 'PATCH', body: JSON.stringify(payload) },
		get(i18n).t('echo.api.meta_artifact_update_error')
	);

export const promoteEchoMetaArtifact = async (
	token: string,
	memoryId: string
): Promise<{ id: string; memory_id: string; memory_importance: number; importance_label: string }> =>
	echoRequestJson<{ id: string; memory_id: string; memory_importance: number; importance_label: string }>(
		`/meta-artifacts/${encodeURIComponent(memoryId)}/promote`,
		token,
		{ method: 'POST' },
		get(i18n).t('echo.api.meta_artifact_promote_error')
	);

export const deleteEchoMetaArtifact = async (
	token: string,
	memoryId: string
): Promise<{ deleted: boolean; memory_id: string; id: string }> =>
	echoRequestJson<{ deleted: boolean; memory_id: string; id: string }>(
		`/meta-artifacts/${encodeURIComponent(memoryId)}`,
		token,
		{ method: 'DELETE' },
		get(i18n).t('echo.api.meta_artifact_delete_error')
	);

// ============================================================================
// WINDOW MANAGER ECHO (/echo/v1/wm)
// ============================================================================

export const getEchoWmChatSnapshot = async (
	token: string,
	chatId: string,
	refresh: boolean = false
): Promise<any> => {
	const targetCid = chatId && chatId.trim() ? chatId.trim() : '_new';
	const query = refresh ? '?refresh=1' : '';
	return echoRequestJson<any>(
		`/wm/chat/${encodeURIComponent(targetCid)}${query}`,
		token,
		{ method: 'GET' },
		get(i18n).t('echo.api.wm_snapshot_error')
	);
};

type EchoWmWsRpcSender = (payload: Record<string, any>) => Promise<any> | null;
let _wmWsRpcSender: EchoWmWsRpcSender | null = null;

export const registerEchoWmWsTransport = (sender: EchoWmWsRpcSender | null): void => {
	_wmWsRpcSender = sender;
};

export const postEchoWmRpc = async (
	token: string,
	payload: Record<string, any>,
	keepalive: boolean = false
): Promise<any> => {
	if (!keepalive && _wmWsRpcSender) {
		const wsAttempt = _wmWsRpcSender(payload);
		if (wsAttempt !== null) {
			try {
				return await wsAttempt;
			} catch {
				// Repli HTTP
			}
		}
	}
	return echoRequestJson<any>(
		'/wm/rpc',
		token,
		{ method: 'POST', body: JSON.stringify(payload), ...(keepalive ? { keepalive: true } : {}) },
		get(i18n).t('echo.api.wm_rpc_error')
	);
};

// ============================================================================
// COGNITION ECHO (/echo/v1/cognition)
// ============================================================================

export interface EchoBrowserFrame {
	file_id?: string;
	filename?: string;
	session_id?: string;
	url?: string;
	action?: string;
	timestamp?: number;
	image_url?: string;
	b64?: string;
	clip_url?: string;
	clip_duration_ms?: number;
	clip_size_bytes?: number;
	retained?: boolean;
	status?: string;
}

export const getEchoBrowserFrames = async (
	token: string,
	chatId: string
): Promise<{ frames: EchoBrowserFrame[] }> =>
	echoRequestJson<{ frames: EchoBrowserFrame[] }>(
		`/cognition/${encodeURIComponent(chatId)}/browser-frames`,
		token,
		{ method: 'GET' },
		get(i18n).t('echo.api.browser_frames_error')
	);

export const getEchoBrowserFrameImageUrl = (chatId: string, fileId: string): string =>
	`${ECHO_API_BASE_URL}/cognition/${encodeURIComponent(chatId)}/browser-frames/${encodeURIComponent(fileId)}/image`;

export const getEchoBrowserFrameClipUrl = (chatId: string, fileId: string): string =>
	`${ECHO_API_BASE_URL}/cognition/${encodeURIComponent(chatId)}/browser-frames/${encodeURIComponent(fileId)}/clip`;

export const getEchoBrowserLiveWsUrl = (chatId: string): string =>
	buildEchoWsUrl(`/cognition/${encodeURIComponent(chatId)}/browser-ws`);

export const retainEchoBrowserFrame = async (
	token: string,
	chatId: string,
	fileId: string,
	retain: boolean
): Promise<{ status: string; file_id: string; retained: boolean; resource_status: string }> =>
	echoRequestJson<{ status: string; file_id: string; retained: boolean; resource_status: string }>(
		`/cognition/${encodeURIComponent(chatId)}/browser-frames/${encodeURIComponent(fileId)}/retain`,
		token,
		{
			method: 'POST',
			body: JSON.stringify({ retain })
		},
		get(i18n).t('echo.api.browser_retain_error')
	);

export const fetchEchoBrowserFrameBlob = async (
	token: string,
	chatId: string,
	fileIdOrUrl: string,
	signal?: AbortSignal
): Promise<Blob> => {
	const target = fileIdOrUrl.startsWith(ECHO_API_BASE_URL)
		? fileIdOrUrl.slice(ECHO_API_BASE_URL.length)
		: fileIdOrUrl.startsWith('/') || fileIdOrUrl.startsWith('http://') || fileIdOrUrl.startsWith('https://')
			? fileIdOrUrl
			: `/cognition/${encodeURIComponent(chatId)}/browser-frames/${encodeURIComponent(fileIdOrUrl)}/image`;
	return echoFetchBlob(target, token, signal);
};

export const getEchoCognitionSnapshot = async (
	token: string,
	chatId: string
): Promise<EchoCognitionSnapshot> =>
	echoRequestJson<EchoCognitionSnapshot>(
		`/cognition/${encodeURIComponent(chatId)}/snapshot`,
		token,
		{ method: 'GET' },
		get(i18n).t('echo.api.cognition_snapshot_error')
	);

export interface EchoSubagentMessageResponse {
	status: 'queued' | 'started' | 'multi';
	sub_sid: string;
	affected_sids?: string[];
	started_sids?: string[];
	queued_sids?: string[];
	queue_length?: number;
}

export const postEchoSubagentMessage = async (
	token: string,
	chatId: string,
	subSid: string,
	content: string,
	targetSids?: string[]
): Promise<EchoSubagentMessageResponse> =>
	echoRequestJson<EchoSubagentMessageResponse>(
		`/cognition/${encodeURIComponent(chatId)}/threads/${encodeURIComponent(subSid)}/message`,
		token,
		{
			method: 'POST',
			body: JSON.stringify({
				content,
				...(targetSids && targetSids.length > 0 ? { target_sids: targetSids } : {})
			})
		},
		get(i18n).t('echo.api.subagent_message_error')
	);

export type EchoSubagentControlAction = 'suspend' | 'resume' | 'kill' | 'close' | 'purge_now';

export interface EchoSubagentControlRequest {
	action: EchoSubagentControlAction;
	directive?: string;
	target_model_key?: 'MODEL_ZEPHYR' | 'MODEL_APOLLO' | 'MODEL_PROMETHEUS' | 'MODEL_ATHENA';
}

export interface EchoSubagentControlResponse {
	status: 'ok' | 'started';
	action: EchoSubagentControlAction;
	sub_sid: string;
	affected_sids: string[];
}

export const postEchoSubagentControl = async (
	token: string,
	chatId: string,
	subSid: string,
	payload: EchoSubagentControlRequest
): Promise<EchoSubagentControlResponse> =>
	echoRequestJson<EchoSubagentControlResponse>(
		`/cognition/${encodeURIComponent(chatId)}/threads/${encodeURIComponent(subSid)}/control`,
		token,
		{ method: 'POST', body: JSON.stringify(payload) },
		get(i18n).t('echo.api.subagent_control_error')
	);

// ============================================================================
// CODEX GIT & FICHIERS (/echo/v1/codex)
// ============================================================================

export interface EchoCodexChatEntry {
	id: string;
	title: string;
}

export interface EchoCodexChatsResponse {
	current: EchoCodexChatEntry;
	others: EchoCodexChatEntry[];
}

export const getEchoCodexChats = async (
	token: string,
	chatId: string
): Promise<EchoCodexChatsResponse> =>
	echoRequestJson<EchoCodexChatsResponse>(
		`/codex/${encodeURIComponent(chatId)}/chats`,
		token,
		{ method: 'GET' },
		get(i18n).t('echo.api.codex_chats_error')
	);

export const getEchoCodexTree = async (
	token: string,
	chatId: string,
	workspace = 'main',
	path = ''
): Promise<any> => {
	const searchParams = new URLSearchParams({ workspace, path });
	return echoRequestJson<any>(
		`/codex/${encodeURIComponent(chatId)}/tree?${searchParams.toString()}`,
		token,
		{ method: 'GET' },
		get(i18n).t('echo.api.codex_tree_error')
	);
};

export const getEchoCodexFile = async (
	token: string,
	chatId: string,
	workspace: string,
	path: string,
	commit?: string
): Promise<any> => {
	const searchParams = new URLSearchParams({ workspace, path });
	if (commit) searchParams.append('commit', commit);
	return echoRequestJson<any>(
		`/codex/${encodeURIComponent(chatId)}/file?${searchParams.toString()}`,
		token,
		{ method: 'GET' },
		get(i18n).t('echo.api.codex_file_read_error')
	);
};

export const getEchoCodexOfficePreview = async (
	token: string,
	chatId: string,
	workspace: string,
	path: string,
	commit?: string
): Promise<{ markdown: string; truncated: boolean; empty: boolean }> => {
	const searchParams = new URLSearchParams({ workspace, path });
	if (commit) searchParams.append('commit', commit);
	return echoRequestJson<{ markdown: string; truncated: boolean; empty: boolean }>(
		`/codex/${encodeURIComponent(chatId)}/office-preview?${searchParams.toString()}`,
		token,
		{ method: 'GET' },
		get(i18n).t('echo.api.codex_file_read_error')
	);
};

export const saveEchoCodexFile = async (
	token: string,
	chatId: string,
	payload: { workspace: string; path: string; content: string; message?: string }
): Promise<any> =>
	echoRequestJson<any>(
		`/codex/${encodeURIComponent(chatId)}/file`,
		token,
		{ method: 'PUT', body: JSON.stringify(payload) },
		get(i18n).t('echo.api.codex_file_save_error')
	);

export const deleteEchoCodexFile = async (
	token: string,
	chatId: string,
	workspace: string,
	path: string
): Promise<any> => {
	const searchParams = new URLSearchParams({ workspace, path });
	return echoRequestJson<any>(
		`/codex/${encodeURIComponent(chatId)}/file?${searchParams.toString()}`,
		token,
		{ method: 'DELETE' },
		get(i18n).t('echo.api.codex_file_delete_error')
	);
};

export interface EchoCodexVersionEntry {
	hash: string;
	hash_full: string;
	message: string;
	author?: string;
	timestamp?: number;
}

export const getEchoCodexLog = async (
	token: string,
	chatId: string,
	workspace = 'main',
	path = '',
	limit = 30
): Promise<any> => {
	const searchParams = new URLSearchParams({ workspace, path, limit: limit.toString() });
	return echoRequestJson<any>(
		`/codex/${encodeURIComponent(chatId)}/log?${searchParams.toString()}`,
		token,
		{ method: 'GET' },
		get(i18n).t('echo.api.codex_log_error')
	);
};

export const getEchoCodexDiff = async (
	token: string,
	chatId: string,
	workspace: string,
	commitA: string,
	commitB?: string
): Promise<any> => {
	const searchParams = new URLSearchParams({ workspace, commit_a: commitA });
	if (commitB) searchParams.append('commit_b', commitB);
	return echoRequestJson<any>(
		`/codex/${encodeURIComponent(chatId)}/diff?${searchParams.toString()}`,
		token,
		{ method: 'GET' },
		get(i18n).t('echo.api.codex_diff_error')
	);
};

export const downloadEchoCodexFileBlob = async (
	token: string,
	chatId: string,
	workspace: string,
	path: string,
	signal?: AbortSignal,
	commit?: string
): Promise<Blob> => {
	const searchParams = new URLSearchParams({ workspace, path });
	if (commit) searchParams.append('commit', commit);
	return echoFetchBlob(
		`/codex/${encodeURIComponent(chatId)}/download?${searchParams.toString()}`,
		token,
		signal
	);
};

export interface EchoCodexExportTicketResponse {
	ticket: string;
	filename: string;
	expires_in: number;
}

export const createEchoCodexExportTicket = async (
	token: string,
	chatId: string,
	workspace: string
): Promise<EchoCodexExportTicketResponse> => {
	const searchParams = new URLSearchParams({ workspace });
	return echoRequestJson<EchoCodexExportTicketResponse>(
		`/codex/${encodeURIComponent(chatId)}/export-ticket?${searchParams.toString()}`,
		token,
		{ method: 'POST' },
		get(i18n).t('echo.api.codex_export_error')
	);
};

export const buildEchoCodexExportDownloadUrl = (ticket: string): string =>
	`${ECHO_API_BASE_URL}/codex/export/${encodeURIComponent(ticket)}`;

export const mkdirEchoCodex = async (
	token: string,
	chatId: string,
	workspace: string,
	path: string
): Promise<any> =>
	echoRequestJson<any>(
		`/codex/${encodeURIComponent(chatId)}/mkdir`,
		token,
		{ method: 'POST', body: JSON.stringify({ workspace, path }) },
		get(i18n).t('echo.api.codex_mkdir_error')
	);

export const renameEchoCodex = async (
	token: string,
	chatId: string,
	workspace: string,
	old_path: string,
	new_path: string
): Promise<any> =>
	echoRequestJson<any>(
		`/codex/${encodeURIComponent(chatId)}/rename`,
		token,
		{ method: 'POST', body: JSON.stringify({ workspace, old_path, new_path }) },
		get(i18n).t('echo.api.codex_rename_error')
	);

export const restoreEchoCodexFile = async (
	token: string,
	chatId: string,
	workspace: string,
	path: string,
	commit_hash: string
): Promise<any> =>
	echoRequestJson<any>(
		`/codex/${encodeURIComponent(chatId)}/restore`,
		token,
		{ method: 'POST', body: JSON.stringify({ workspace, path, commit_hash }) },
		get(i18n).t('echo.api.codex_restore_error')
	);

export const uploadEchoCodexFile = async (
	token: string,
	chatId: string,
	workspace: string,
	file: File,
	path: string = ''
): Promise<any> => {
	const formData = new FormData();
	formData.append('file', file);
	formData.append('workspace', workspace);
	formData.append('path', path);

	return echoRequestJson<any>(
		`/codex/${encodeURIComponent(chatId)}/upload`,
		token,
		{ method: 'POST', body: formData },
		get(i18n).t('echo.api.codex_upload_error')
	);
};

export const resolveUniqueCodexMainPath = async (
	token: string,
	chatId: string,
	baseName: string
): Promise<string> => {
	const existingNames = new Set<string>();
	try {
		const treeRes = await getEchoCodexTree(token, chatId, 'main', '');
		const entries = Array.isArray(treeRes?.entries)
			? treeRes.entries
			: Array.isArray(treeRes)
				? treeRes
				: [];
		for (const entry of entries) {
			const name =
				typeof entry === 'string'
					? entry
					: String(entry?.path || entry?.name || entry?.filename || '');
			if (name) {
				existingNames.add(name.replace(/^\/+/, ''));
			}
		}
	} catch {
		// Ignorer si le workspace est vide ou inaccessible
	}

	if (!existingNames.has(baseName)) {
		return baseName;
	}

	const dotIdx = baseName.lastIndexOf('.');
	const stem = dotIdx > 0 ? baseName.slice(0, dotIdx) : baseName;
	const ext = dotIdx > 0 ? baseName.slice(dotIdx) : '';
	let suffix = 2;
	while (existingNames.has(`${stem}_${suffix}${ext}`)) {
		suffix += 1;
	}
	return `${stem}_${suffix}${ext}`;
};

export const decodeDataUrlToFile = (
	dataUrl: string,
	filename: string,
	fallbackMime = 'image/png'
): File | null => {
	if (typeof dataUrl !== 'string' || !dataUrl.startsWith('data:')) {
		return null;
	}
	const commaIdx = dataUrl.indexOf(',');
	if (commaIdx === -1) {
		return null;
	}
	const meta = dataUrl.slice(5, commaIdx);
	const body = dataUrl.slice(commaIdx + 1);
	try {
		let bytes: Uint8Array;
		let mime: string;
		if (meta.endsWith(';base64')) {
			mime = meta.slice(0, -7) || fallbackMime;
			const bin = atob(body);
			bytes = new Uint8Array(bin.length);
			for (let i = 0; i < bin.length; i += 1) {
				bytes[i] = bin.charCodeAt(i);
			}
		} else {
			mime = meta.split(';')[0] || fallbackMime;
			bytes = new TextEncoder().encode(decodeURIComponent(body));
		}
		const file = new File([bytes as BlobPart], filename, { type: mime });
		if (file.size === 0 || file.size > 20 * 1024 * 1024) {
			return null;
		}
		return file;
	} catch {
		return null;
	}
};

export const sendToEchoCodexMain = async (opts: {
	chatId: string;
	baseName: string;
	targetPath?: string;
	content?: string;
	dataUrl?: string;
	blob?: Blob;
	mimeType?: string;
	commitMessage?: string;
}): Promise<{ path: string }> => {
	if (!opts.chatId || opts.chatId.startsWith('local:')) {
		throw new Error(get(i18n).t('echo.codeblock.save_chat_first'));
	}
	const token = getEchoToken();
	const finalPath =
		opts.targetPath || (await resolveUniqueCodexMainPath(token, opts.chatId, opts.baseName));

	if (typeof opts.content === 'string') {
		await saveEchoCodexFile(token, opts.chatId, {
			workspace: 'main',
			path: finalPath,
			content: opts.content,
			message: opts.commitMessage || `Send ${finalPath} from chat to Codex`
		});
		return { path: finalPath };
	}

	let file: File | null = null;
	if (typeof opts.dataUrl === 'string') {
		file = decodeDataUrlToFile(opts.dataUrl, finalPath, opts.mimeType || 'image/png');
	} else if (opts.blob instanceof Blob) {
		file = new File([opts.blob], finalPath, {
			type: opts.mimeType || opts.blob.type || 'image/png'
		});
	}

	if (!file || file.size === 0 || file.size > 20 * 1024 * 1024) {
		throw new Error(get(i18n).t('echo.api.codex_upload_error'));
	}

	const res = await uploadEchoCodexFile(token, opts.chatId, 'main', file, '');
	return { path: res?.path || finalPath };
};

export interface EchoCodexAiEditPayload {
	workspace: string;
	path: string;
	instruction?: string;
	quick_action?:
		| 'shorter'
		| 'longer'
		| 'comment'
		| 'uncomment'
		| 'refactor'
		| 'fix'
		| 'tests'
		| 'optimize';
	content: string;
	selection?: string | null;
	language?: string;
	model?: string;
}

export const aiEditEchoCodexFile = async (
	token: string,
	chatId: string,
	payload: EchoCodexAiEditPayload
): Promise<{
	status: string;
	modified_content: string;
	model_used: string;
	path: string;
	workspace: string;
}> =>
	echoRequestJson<{
		status: string;
		modified_content: string;
		model_used: string;
		path: string;
		workspace: string;
	}>(
		`/codex/${encodeURIComponent(chatId)}/ai-edit`,
		token,
		{ method: 'POST', body: JSON.stringify(payload) },
		get(i18n).t('echo.api.codex_ai_edit_error')
	);

// ============================================================================
// COFFRE & IDENTITÉ (/echo/v1/vault)
// ============================================================================

export interface EchoVaultSecretItem {
	service: string;
	account_id: string;
	has_secret: boolean;
	is_structured: boolean;
	public_fields: Record<string, string>;
	configured_secret_fields: string[];
	secret_kv_keys?: Record<string, string[]>;
}

export interface EchoVaultSecretsListResponse {
	items: EchoVaultSecretItem[];
	count: number;
}

export interface EchoVaultSavePayload {
	service: string;
	account_id: string;
	secret: string;
	mode?: 'upsert' | 'create' | 'update';
	clear_fields?: string[];
}

export const listEchoVaultSecrets = async (token: string): Promise<EchoVaultSecretsListResponse> =>
	echoRequestJson<EchoVaultSecretsListResponse>(
		'/vault/secrets',
		token,
		{ method: 'GET' },
		get(i18n).t('echo.api.vault_list_error')
	);

export const saveEchoVaultSecret = async (
	token: string,
	payload: EchoVaultSavePayload
): Promise<any> =>
	echoRequestJson<any>(
		'/vault/secrets',
		token,
		{ method: 'PUT', body: JSON.stringify(payload) },
		get(i18n).t('echo.api.vault_save_error')
	);

export const deleteEchoVaultSecret = async (
	token: string,
	service: string,
	accountId: string
): Promise<any> =>
	echoRequestJson<any>(
		`/vault/secrets/${encodeURIComponent(service)}/${encodeURIComponent(accountId)}`,
		token,
		{ method: 'DELETE' },
		get(i18n).t('echo.api.vault_delete_error')
	);

export interface EchoVaultSchemaField {
	id: string;
	label: string;
	type?: 'text' | 'password' | 'textarea' | 'textarea_secret' | 'select' | 'kv_list' | string;
	required?: boolean;
	secret?: boolean;
	default?: string;
	options?: Array<{ value: string; label: string }>;
	json_kind?: 'array' | 'object' | string;
	help?: string;
	placeholder?: string;
	key_placeholder?: string;
	value_placeholder?: string;
	[key: string]: any;
}

export interface EchoVaultServiceSchema {
	name: string;
	category?: string;
	optional_only?: boolean;
	native_tools?: string[];
	modal_hint?: string;
	account_label?: string;
	account_placeholder?: string;
	account_default?: string;
	account_pattern?: string;
	account_help?: string;
	validation_rule?: string;
	fields?: EchoVaultSchemaField[];
	[key: string]: any;
}

export interface EchoVaultSchemasResponse {
	broker_available: boolean;
	schemas: Record<string, EchoVaultServiceSchema>;
}

export const getEchoVaultSchemas = async (token: string): Promise<EchoVaultSchemasResponse> =>
	echoRequestJson<EchoVaultSchemasResponse>(
		'/vault/schemas',
		token,
		{ method: 'GET' },
		get(i18n).t('echo.api.vault_schemas_error')
	);

export interface EchoSlashCommandItem {
	id: string;
	slash: string;
	aliases: string[];
	accepts_args: boolean;
	ui_description: string;
}

let _cachedSlashCommands: EchoSlashCommandItem[] | null = null;

export const getEchoSlashCommands = async (token: string): Promise<EchoSlashCommandItem[]> => {
	if (_cachedSlashCommands) return _cachedSlashCommands;
	const res = await echoRequestJson<{ commands?: EchoSlashCommandItem[] }>(
		'/wm/commands',
		token,
		{ method: 'GET' },
		get(i18n).t('echo.api.slash_commands_error')
	);
	const items = Array.isArray(res?.commands) ? res.commands : [];
	_cachedSlashCommands = items;
	return items;
};

export interface EchoSshHostCapabilities {
	ssh: boolean | null;
	sftp: boolean | null;
	ssh_error?: string | null;
	sftp_error?: string | null;
	checked_at?: number;
}

export interface EchoSshTargetItem {
	account_id: string;
	host: string;
	port: number;
	user: string;
	description: string;
	has_certificate: boolean;
	capabilities?: EchoSshHostCapabilities | null;
}

export interface EchoRemotePermissions {
	ssh_read: boolean;
	ssh_exec: boolean;
	sftp_ro: boolean;
	sftp_rw: boolean;
}

export interface EchoChatRemotePermissionsState {
	chat_id?: string;
	permissions: EchoRemotePermissions;
	defaults: EchoRemotePermissions;
	overridden: boolean;
}

export interface EchoSftpEntry {
	name: string;
	path: string;
	is_dir: boolean;
	is_link: boolean;
	size: number;
	mtime: number;
	permissions: string;
}

export interface EchoSftpListResponse {
	path: string;
	entries: EchoSftpEntry[];
	truncated: boolean;
	total: number;
	account_id?: string;
	target?: string;
}

export interface EchoTerminalSessionInfo {
	id: string;
	chat_id: string;
	user_id?: string;
	name: string;
	mode: 'local' | 'ssh' | 'windows';
	account_id: string;
	target: string;
	alive: boolean;
	agent_locked: boolean;
	permissions?: EchoRemotePermissions;
	capabilities?: EchoSshHostCapabilities | null;
	cursor?: number;
	created_at?: number;
	last_activity_at?: number;
	_closed?: boolean;
}

export const getEchoTerminalSshTargets = async (token: string): Promise<EchoSshTargetItem[]> => {
	const res = await echoRequestJson<{ items?: EchoSshTargetItem[]; count?: number } | EchoSshTargetItem[]>(
		'/terminals/ssh-targets',
		token,
		{ method: 'GET' },
		get(i18n).t('echo.api.terminal_ssh_targets_error')
	);
	if (Array.isArray(res)) return res;
	return Array.isArray(res?.items) ? res.items : [];
};

export const probeEchoSshTarget = async (
	token: string,
	accountId: string,
	chatId?: string
): Promise<{
	account_id: string;
	target: string;
	capabilities: EchoSshHostCapabilities;
}> => {
	const cid = String(chatId || '').trim();
	const query = cid ? `?chat_id=${encodeURIComponent(cid)}` : '';
	return echoRequestJson(
		`/terminals/ssh-targets/${encodeURIComponent(accountId)}/probe${query}`,
		token,
		{ method: 'POST' },
		get(i18n).t('echo.api.ssh_probe_error')
	);
};

export const listEchoChatTerminals = async (
	token: string,
	chatId: string
): Promise<EchoTerminalSessionInfo[]> => {
	const res = await echoRequestJson<
		{ items?: EchoTerminalSessionInfo[]; count?: number } | EchoTerminalSessionInfo[]
	>(
		`/terminals/${encodeURIComponent(chatId)}`,
		token,
		{ method: 'GET' },
		get(i18n).t('echo.api.terminal_list_error')
	);
	if (Array.isArray(res)) return res;
	return Array.isArray(res?.items) ? res.items : [];
};

export const openEchoTerminalSession = async (
	token: string,
	chatId: string,
	payload: { mode?: 'local' | 'ssh' | 'windows'; account_id?: string; name?: string }
): Promise<EchoTerminalSessionInfo> =>
	echoRequestJson<EchoTerminalSessionInfo>(
		`/terminals/${encodeURIComponent(chatId)}/open`,
		token,
		{ method: 'POST', body: JSON.stringify(payload) },
		get(i18n).t('echo.api.terminal_open_error')
	);

export const setEchoTerminalLock = async (
	token: string,
	chatId: string,
	sessionId: string,
	agentLocked: boolean
): Promise<EchoTerminalSessionInfo> =>
	echoRequestJson<EchoTerminalSessionInfo>(
		`/terminals/${encodeURIComponent(chatId)}/${encodeURIComponent(sessionId)}/lock`,
		token,
		{ method: 'PATCH', body: JSON.stringify({ agent_locked: agentLocked }) },
		get(i18n).t('echo.api.terminal_lock_error')
	);

export const closeEchoTerminalSession = async (
	token: string,
	chatId: string,
	sessionId: string
): Promise<{ status: string; id: string }> =>
	echoRequestJson<{ status: string; id: string }>(
		`/terminals/${encodeURIComponent(chatId)}/${encodeURIComponent(sessionId)}`,
		token,
		{ method: 'DELETE' },
		get(i18n).t('echo.api.terminal_close_error')
	);

export const getEchoRemotePermissionsDefaults = async (
	token: string
): Promise<EchoRemotePermissions> => {
	const res = await echoRequestJson<{ permissions: EchoRemotePermissions }>(
		'/terminals/permissions/defaults',
		token,
		{ method: 'GET' },
		get(i18n).t('echo.api.remote_permissions_error')
	);
	return res.permissions;
};

export const updateEchoRemotePermissionsDefaults = async (
	token: string,
	patch: Partial<EchoRemotePermissions>
): Promise<EchoRemotePermissions> => {
	const res = await echoRequestJson<{ permissions: EchoRemotePermissions }>(
		'/terminals/permissions/defaults',
		token,
		{ method: 'PUT', body: JSON.stringify(patch) },
		get(i18n).t('echo.api.remote_permissions_error')
	);
	return res.permissions;
};

export const getEchoChatRemotePermissions = async (
	token: string,
	chatId: string
): Promise<EchoChatRemotePermissionsState> =>
	echoRequestJson<EchoChatRemotePermissionsState>(
		`/terminals/${encodeURIComponent(chatId)}/permissions`,
		token,
		{ method: 'GET' },
		get(i18n).t('echo.api.remote_permissions_error')
	);

export const updateEchoChatRemotePermissions = async (
	token: string,
	chatId: string,
	patch: Partial<EchoRemotePermissions>
): Promise<EchoChatRemotePermissionsState> =>
	echoRequestJson<EchoChatRemotePermissionsState>(
		`/terminals/${encodeURIComponent(chatId)}/permissions`,
		token,
		{ method: 'PATCH', body: JSON.stringify(patch) },
		get(i18n).t('echo.api.remote_permissions_error')
	);

export const resetEchoChatRemotePermissions = async (
	token: string,
	chatId: string
): Promise<EchoChatRemotePermissionsState> =>
	echoRequestJson<EchoChatRemotePermissionsState>(
		`/terminals/${encodeURIComponent(chatId)}/permissions`,
		token,
		{ method: 'DELETE' },
		get(i18n).t('echo.api.remote_permissions_error')
	);

export const listEchoSftp = async (
	token: string,
	chatId: string,
	accountId: string,
	remotePath = '.'
): Promise<EchoSftpListResponse> =>
	echoRequestJson<EchoSftpListResponse>(
		`/terminals/${encodeURIComponent(chatId)}/sftp/list`,
		token,
		{
			method: 'POST',
			body: JSON.stringify({ account_id: accountId, remote_path: remotePath })
		},
		get(i18n).t('echo.api.sftp_error')
	);

export const statEchoSftp = async (
	token: string,
	chatId: string,
	accountId: string,
	remotePath: string
): Promise<EchoSftpEntry> =>
	echoRequestJson<EchoSftpEntry>(
		`/terminals/${encodeURIComponent(chatId)}/sftp/stat`,
		token,
		{
			method: 'POST',
			body: JSON.stringify({ account_id: accountId, remote_path: remotePath })
		},
		get(i18n).t('echo.api.sftp_error')
	);

export const downloadEchoSftpToCodex = async (
	token: string,
	chatId: string,
	payload: {
		account_id: string;
		remote_path: string;
		workspace: 'main' | 'sandbox';
		local_path?: string;
		overwrite?: boolean;
		recursive?: boolean;
	}
): Promise<any> =>
	echoRequestJson<any>(
		`/terminals/${encodeURIComponent(chatId)}/sftp/download`,
		token,
		{ method: 'POST', body: JSON.stringify(payload) },
		get(i18n).t('echo.api.sftp_error')
	);

export const uploadEchoSftpFromCodex = async (
	token: string,
	chatId: string,
	payload: {
		account_id: string;
		workspace: 'main' | 'sandbox';
		local_path: string;
		remote_path?: string;
		overwrite?: boolean;
		recursive?: boolean;
	}
): Promise<any> =>
	echoRequestJson<any>(
		`/terminals/${encodeURIComponent(chatId)}/sftp/upload`,
		token,
		{ method: 'POST', body: JSON.stringify(payload) },
		get(i18n).t('echo.api.sftp_error')
	);

export const mkdirEchoSftp = async (
	token: string,
	chatId: string,
	payload: { account_id: string; remote_path: string; parents?: boolean }
): Promise<any> =>
	echoRequestJson<any>(
		`/terminals/${encodeURIComponent(chatId)}/sftp/mkdir`,
		token,
		{ method: 'POST', body: JSON.stringify(payload) },
		get(i18n).t('echo.api.sftp_error')
	);

export const renameEchoSftp = async (
	token: string,
	chatId: string,
	payload: { account_id: string; old_path: string; new_path: string }
): Promise<any> =>
	echoRequestJson<any>(
		`/terminals/${encodeURIComponent(chatId)}/sftp/rename`,
		token,
		{ method: 'POST', body: JSON.stringify(payload) },
		get(i18n).t('echo.api.sftp_error')
	);

export const deleteEchoSftp = async (
	token: string,
	chatId: string,
	payload: { account_id: string; remote_path: string; recursive?: boolean }
): Promise<any> =>
	echoRequestJson<any>(
		`/terminals/${encodeURIComponent(chatId)}/sftp/delete`,
		token,
		{ method: 'POST', body: JSON.stringify(payload) },
		get(i18n).t('echo.api.sftp_error')
	);
