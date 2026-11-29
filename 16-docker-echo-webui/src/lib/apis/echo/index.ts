// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
import { WEBUI_BASE_URL } from '$lib/constants';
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

const buildEchoHeaders = (token: string, body?: BodyInit | null, extra?: HeadersInit): Headers => {
	const headers = new Headers(extra);
	if (!headers.has('Accept')) {
		headers.set('Accept', 'application/json');
	}
	if (!(body instanceof FormData) && !headers.has('Content-Type')) {
		headers.set('Content-Type', 'application/json');
	}
	if (token && !headers.has('authorization')) {
		headers.set('authorization', `Bearer ${token}`);
	}
	return headers;
};

const extractEchoErrorMessage = async (res: Response, defaultError: string): Promise<string> => {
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
	defaultError = 'Echo API error'
): Promise<T> {
	const res = await fetch(`${ECHO_API_BASE_URL}${path}`, {
		...init,
		headers: buildEchoHeaders(token, init.body, init.headers)
	});

	if (!res.ok) {
		throw new Error(await extractEchoErrorMessage(res, defaultError));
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
	const res = await fetch(url, {
		method: 'GET',
		headers: token ? { Authorization: `Bearer ${token}` } : undefined,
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
		axioms: number;
	};
}

// ============================================================================
// SKILLS ECHO (/echo/v1/skills)
// ============================================================================

export const listEchoSkills = async (token: string): Promise<EchoSkillItem[]> =>
	echoRequestJson<EchoSkillItem[]>('/skills/', token, { method: 'GET' }, 'Échec de chargement des skills');

export const getEchoSkill = async (token: string, skillId: string): Promise<EchoSkillItem> =>
	echoRequestJson<EchoSkillItem>(
		`/skills/${encodeURIComponent(skillId)}`,
		token,
		{ method: 'GET' },
		'Skill introuvable'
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
		'Échec de sauvegarde du skill'
	);

export const deleteEchoSkill = async (
	token: string,
	skillId: string
): Promise<{ deleted: boolean; id: string }> =>
	echoRequestJson<{ deleted: boolean; id: string }>(
		`/skills/${encodeURIComponent(skillId)}`,
		token,
		{ method: 'DELETE' },
		'Échec de suppression du skill'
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
		'Échec de chargement des méta-artéfacts'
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
		'Échec de création du méta-artéfact'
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
		'Échec de mise à jour du méta-artéfact'
	);

export const promoteEchoMetaArtifact = async (
	token: string,
	memoryId: string
): Promise<{ id: string; memory_id: string; memory_importance: number; importance_label: string }> =>
	echoRequestJson<{ id: string; memory_id: string; memory_importance: number; importance_label: string }>(
		`/meta-artifacts/${encodeURIComponent(memoryId)}/promote`,
		token,
		{ method: 'POST' },
		'Échec de promotion du méta-artéfact'
	);

export const deleteEchoMetaArtifact = async (
	token: string,
	memoryId: string
): Promise<{ deleted: boolean; memory_id: string; id: string }> =>
	echoRequestJson<{ deleted: boolean; memory_id: string; id: string }>(
		`/meta-artifacts/${encodeURIComponent(memoryId)}`,
		token,
		{ method: 'DELETE' },
		'Échec de suppression du méta-artéfact'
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
		'Échec du snapshot Window Manager'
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
		'Échec appel RPC Window Manager'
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
		'Échec de lecture des captures navigateur'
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
		'Échec de mise à jour de conservation de la capture'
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
		'Échec du snapshot cognition'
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
		"Échec d'envoi du message au sous-agent"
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
		'Échec du pilotage du sous-agent'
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
		'Échec de lecture des conversations Codex'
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
		'Échec de lecture de l’arborescence Codex'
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
		'Échec de lecture du fichier Codex'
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
		'Échec d’enregistrement du fichier Codex'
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
		'Échec de suppression du fichier Codex'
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
		'Échec de lecture de l’historique Codex'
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
		'Échec de calcul du diff Codex'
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
		"Échec de préparation de l'export ZIP"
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
		'Échec de création du dossier Codex'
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
		'Échec de renommage Codex'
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
		'Échec de restauration Codex'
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
		"Échec de l'importation du fichier Codex"
	);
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
		"Échec de l'édition IA du fichier Codex"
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
		'Échec de lecture des secrets Vault'
	);

export const saveEchoVaultSecret = async (
	token: string,
	payload: EchoVaultSavePayload
): Promise<any> =>
	echoRequestJson<any>(
		'/vault/secrets',
		token,
		{ method: 'PUT', body: JSON.stringify(payload) },
		'Échec d’enregistrement du secret Vault'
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
		'Échec de suppression du secret Vault'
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
		'Échec de lecture des schémas de connecteurs'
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
		'Échec de lecture des commandes ECHO'
	);
	const items = Array.isArray(res?.commands) ? res.commands : [];
	_cachedSlashCommands = items;
	return items;
};

export interface EchoSshTargetItem {
	account_id: string;
	host: string;
	port: number;
	user: string;
	description: string;
	has_certificate: boolean;
}

export interface EchoTerminalSessionInfo {
	id: string;
	chat_id: string;
	user_id?: string;
	name: string;
	mode: 'local' | 'ssh';
	account_id: string;
	target: string;
	alive: boolean;
	agent_locked: boolean;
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
		'Échec de lecture des cibles SSH'
	);
	if (Array.isArray(res)) return res;
	return Array.isArray(res?.items) ? res.items : [];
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
		'Échec de lecture des terminaux de la conversation'
	);
	if (Array.isArray(res)) return res;
	return Array.isArray(res?.items) ? res.items : [];
};

export const openEchoTerminalSession = async (
	token: string,
	chatId: string,
	payload: { mode?: 'local' | 'ssh'; account_id?: string; name?: string }
): Promise<EchoTerminalSessionInfo> =>
	echoRequestJson<EchoTerminalSessionInfo>(
		`/terminals/${encodeURIComponent(chatId)}/open`,
		token,
		{ method: 'POST', body: JSON.stringify(payload) },
		'Échec d’ouverture du terminal'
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
		'Échec de mise à jour du verrou terminal'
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
		'Échec de fermeture du terminal'
	);
