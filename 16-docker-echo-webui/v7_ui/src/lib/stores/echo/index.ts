// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1
import { get, writable } from 'svelte/store';
import { toast } from 'svelte-sonner';
import i18n from '$lib/i18n';
import { chatId } from '$lib/stores';
import { setChatPendingApproval } from '$lib/stores/chatList';
import { printIsolatedElement } from '$lib/utils/echoPrint';
import {
	ECHO_API_BASE_URL,
	buildEchoWsUrl,
	getEchoChatRemotePermissions,
	getEchoCognitionSnapshot,
	getEchoTerminalSshTargets,
	getEchoToken,
	postEchoWmRpc,
	probeEchoSshTarget,
	registerEchoWmWsTransport,
	type EchoChatRemotePermissionsState,
	type EchoRemotePermissions,
	type EchoSshHostCapabilities,
	type EchoSshTargetItem,
	type EchoTerminalSessionInfo
} from '$lib/apis/echo';
import type { EchoCompactionCheckpoint } from '$lib/apis/echo/chat_actions';
import {
	getEchoChannelState,
	listEchoChannels,
	markEchoChannelRead,
	type EchoChannelInviteItem,
	type EchoChannelState,
	type EchoChannelSummary,
	type EchoPartnerWhisper
} from '$lib/apis/echo/channels';
import {
	getEchoDesktopModeLabel,
	listEchoDesktopDevices,
	normalizeEchoDesktopMode,
	type EchoDesktopDevice,
	type EchoDesktopMode
} from '$lib/apis/echo/desktop';
import { getLlmAuthStatus, type LlmAuthStatusResponse } from '$lib/apis/echo/llm_auth';
import { getEchoPricingRates, type EchoPricingRatesResponse } from '$lib/apis/echo/telemetry';
import { isSavedChatId } from '$lib/utils/chatId';

export type { EchoDesktopDevice, EchoDesktopMode };

export interface EchoContextGaugePayload {
	chat_id?: string;
	max_tokens?: number;
	total_tokens?: number;
	percentage?: number;
	is_pending?: boolean;
	cached_tokens?: number;
	prompt_tokens?: number;
	generation_tokens?: number;
	delta_tokens?: number;
	delta_capacity?: number;
	compaction_count?: number;
	compacted_turns?: number;
	tenant_id?: string;
	plan_name?: string;
	credits_val?: string;
	quota_str?: string;
	totalTokenCount?: number;
	cachedContentTokenCount?: number;
	promptTokenCount?: number;
	candidatesTokenCount?: number;
	user_email?: string;
	user_tier?: string;
	project_id?: string;
	auth_sources?: string[];
	quota_fraction?: number;
	quota_reset?: string;
	quota_type?: string;
	quota_model?: string;
	quota_rpd_rem?: string | number;
	quota_rpd_lim?: string | number;
	quota_rpm_rem?: string | number;
	quota_rpm_lim?: string | number;
	quota_5h_fraction?: number | null;
	quota_5h_reset?: string;
	quota_5h_disabled?: boolean;
	quota_weekly_fraction?: number | null;
	quota_weekly_reset?: string;
	delta?: {
		delta_total?: number;
		capacity_lost_pct?: number;
		growth_pct?: number;
		delta_quota_5h?: number | null;
		delta_quota_weekly?: number | null;
		[key: string]: any;
	};
	quotas?: {
		five_hour_usage?: number;
		five_hour_limit?: number;
		five_hour_pct?: number;
		weekly_usage?: number;
		weekly_limit?: number;
		weekly_pct?: number;
		rpd_usage?: number;
		rpd_limit?: number;
		reset_seconds?: number;
		[key: string]: any;
	};
	engine_id?: string;
	engine_label?: string;
	quota_mode?: 'windows_5h_weekly' | 'usage_ledger' | 'unmetered' | string;
	quota_payload?: {
		mode?: string;
		totals?: {
			input_tokens?: number;
			cached_tokens?: number;
			output_tokens?: number;
			estimated_cost_usd?: number;
			requests_count?: number;
		};
		by_model?: Record<string, any>;
		[key: string]: any;
	};
	[key: string]: any;
}

export interface EchoCanvasFrame {
	id: string;
	title?: string;
	html?: string;
	src?: string;
	width?: string;
	height?: string;
	run_id?: string;
	server_status?: 'running' | 'completed' | 'killed' | 'error' | 'timeout' | string;
	exit_code?: number | null;
	updated_at?: number;
	created_at?: number;
	chat_id?: string;
	options?: Record<string, any>;
	[key: string]: any;
}

export interface EchoCognitionStep {
	sub_sid: string;
	step_index: number;
	role_id?: string;
	role: string;
	content: any;
	thought_signature?: string | null;
	updated_at?: number;
	origin?: 'orchestrator' | 'human' | 'peer' | 'handoff' | 'tool';
	clean_text?: string;
	model_key?: string | null;
	escalation_target?: string | null;
	is_question?: boolean;
	pending_tool_calls?: boolean | { name: string; args?: any }[];
	participant_label?: string;
}

export type EchoSubagentStatus =
	| 'running'
	| 'idle'
	| 'completed'
	| 'pending_question'
	| 'suspended'
	| 'suspended_checkpoint'
	| 'suspended_pare_alert'
	| 'killed'
	| 'error'
	| 'purged';

export interface EchoCognitionThreadMeta {
	sub_sid?: string;
	role_id?: string;
	role?: string;
	role_name?: string;
	skill_id?: string | null;
	engine?:
		| 'delegate'
		| 'navigator'
		| 'council'
		| 'council_synthesis'
		| 'phalanx'
		| 'deep_research'
		| 'n8n_grapher'
		| 'data_broker'
		| 'image_gen'
		| string;
	status?: EchoSubagentStatus | string;
	slice_turns_used?: number;
	slice_turns_limit?: number;
	slice_timeout_sec?: number;
	total_turns_used?: number;
	slice_calls_used?: number;
	slice_calls_limit?: number;
	total_calls_used?: number;
	consecutive_errors?: number;
	checkpoint_reason?: string | null;
	purged_at?: number | null;
	purge_expires_at?: number | null;
	group_id?: string | null;
	updated_at?: number;
	updated_at_ms?: number;
	thread_type?:
		| 'web'
		| 'council'
		| 'phalanx'
		| 'deep_research'
		| 'n8n_grapher'
		| 'data_broker'
		| 'image_gen'
		| 'expert'
		| 'agent';
	icon?: string;
	color?: string;
	display_label?: string;
	model_key?: string | null;
	is_running?: boolean;
	member_role?: 'participant' | 'synthesis' | 'strategist' | 'captain' | 'hoplite' | 'agent' | string;
	role_order?: number;
	has_tool_loop?: boolean;
	is_addressable?: boolean;
	parent_sid?: string | null;
	depth?: number;
	can_delegate?: boolean;
	[key: string]: any;
}

export interface EchoCognitionQueuedMsg {
	id?: string;
	content: string;
	user_id?: string;
	created_at?: number;
	[key: string]: any;
}

export interface EchoCognitionGroup {
	id?: string;
	group_id?: string;
	thread_type?: string;
	group_type?: string;
	icon: string;
	color: string;
	display_label?: string;
	label?: string;
	member_sids?: string[];
	threads?: string[];
	participant_labels?: Record<string, string>;
	model_keys?: string[];
	group_status?: EchoSubagentStatus | string;
	is_running: boolean;
	purge_expires_at?: number | null;
	updated_at: number;
	steps_count?: number;
	merged_steps?: EchoCognitionStep[];
}

export interface EchoCognitionToolCall {
	entry_id?: string;
	source?: 'orchestrator' | 'subagent' | string;
	call_id?: string | null;
	signature?: string | null;
	function_name: string;
	args?: any;
	args_json?: any;
	message_id?: string | null;
	timestamp?: number;
	sub_sid?: string | null;
	group_id?: string | null;
	group_label?: string | null;
	actor_label?: string | null;
	actor_icon?: string | null;
	actor_color?: string | null;
	step_index?: number | null;
	part_index?: number | null;
}

export interface EchoCognitionSnapshot {
	chat_id: string;
	threads: Record<string, EchoCognitionStep[]>;
	thread_meta: Record<string, EchoCognitionThreadMeta>;
	grouped_threads?: EchoCognitionGroup[];
	queued_messages: Record<string, EchoCognitionQueuedMsg[]>;
	tool_calls: EchoCognitionToolCall[];
	active_count: number;
	purged_count?: number;
	running_count: number;
	total_count: number;
	updated_at: number;
}

export const ECHO_COGNITIVE_MODELS: Record<
	string,
	{ key: string; label: string; labelKey: string; icon: string; badgeClass: string }
> = {
	MODEL_ZEPHYR: {
		key: 'MODEL_ZEPHYR',
		label: 'Zephyr',
		labelKey: 'echo.cognition.model_zephyr',
		icon: '⚡',
		badgeClass: 'bg-sky-500/15 text-sky-400 border-sky-500/30'
	},
	MODEL_APOLLO: {
		key: 'MODEL_APOLLO',
		label: 'Apollo',
		labelKey: 'echo.cognition.model_apollo',
		icon: '☀️',
		badgeClass: 'bg-amber-500/15 text-amber-400 border-amber-500/30'
	},
	MODEL_PROMETHEUS: {
		key: 'MODEL_PROMETHEUS',
		label: 'Prometheus',
		labelKey: 'echo.cognition.model_prometheus',
		icon: '🔥',
		badgeClass: 'bg-orange-500/15 text-orange-400 border-orange-500/30'
	},
	MODEL_ATHENA: {
		key: 'MODEL_ATHENA',
		label: 'Athena',
		labelKey: 'echo.cognition.model_athena',
		icon: '🦉',
		badgeClass: 'bg-purple-500/15 text-purple-400 border-purple-500/30'
	}
};

export interface EchoPantheonModelSpec {
	key: string;
	role: string;
	label: string;
	labelKey: string;
	icon: string;
	badgeClass: string;
	conversationalPyramid: boolean;
}

export const ECHO_PANTHEON_MODELS: Record<string, EchoPantheonModelSpec> = {
	MODEL_ZEPHYR: {
		...ECHO_COGNITIVE_MODELS.MODEL_ZEPHYR,
		role: 'chat',
		conversationalPyramid: true
	},
	MODEL_APOLLO: {
		...ECHO_COGNITIVE_MODELS.MODEL_APOLLO,
		role: 'chat',
		conversationalPyramid: true
	},
	MODEL_PROMETHEUS: {
		...ECHO_COGNITIVE_MODELS.MODEL_PROMETHEUS,
		role: 'chat',
		conversationalPyramid: true
	},
	MODEL_ATHENA: {
		...ECHO_COGNITIVE_MODELS.MODEL_ATHENA,
		role: 'chat',
		conversationalPyramid: true
	},
	MODEL_DIONYSOS: {
		key: 'MODEL_DIONYSOS',
		role: 'distill',
		label: 'Dionysos',
		labelKey: 'echo.cognition.model_dionysos',
		icon: '⚗️',
		badgeClass: 'bg-pink-500/15 text-pink-400 border-pink-500/30',
		conversationalPyramid: false
	},
	MODEL_HERMES: {
		key: 'MODEL_HERMES',
		role: 'stt',
		label: 'Hermes',
		labelKey: 'echo.cognition.model_hermes',
		icon: '🎙️',
		badgeClass: 'bg-emerald-500/15 text-emerald-400 border-emerald-500/30',
		conversationalPyramid: false
	},
	MODEL_PEITHO: {
		key: 'MODEL_PEITHO',
		role: 'tts',
		label: 'Peitho',
		labelKey: 'echo.cognition.model_peitho',
		icon: '🔊',
		badgeClass: 'bg-indigo-500/15 text-indigo-400 border-indigo-500/30',
		conversationalPyramid: false
	},
	MODEL_HEPHAESTUS: {
		key: 'MODEL_HEPHAESTUS',
		role: 'image_gen',
		label: 'Hephaestus',
		labelKey: 'echo.cognition.model_hephaestus',
		icon: '🎨',
		badgeClass: 'bg-stone-500/15 text-stone-400 border-stone-500/30',
		conversationalPyramid: false
	}
};

export function getEchoModelBadge(modelKey?: string | null) {
	if (!modelKey) return null;
	const meta = get(echoLlmCatalog)?.logical_models?.find((m) => m.key === modelKey);
	const base = ECHO_COGNITIVE_MODELS[modelKey] ?? ECHO_PANTHEON_MODELS[modelKey];
	if (base) {
		if (!meta?.label && !meta?.label_i18n && !meta?.icon && !meta?.role) {
			return base;
		}
		return {
			...base,
			...(meta.label ? { label: meta.label } : {}),
			...(meta.label_i18n ? { labelKey: meta.label_i18n } : {}),
			...(meta.icon ? { icon: meta.icon } : {}),
			...(meta.role ? { role: meta.role } : {})
		};
	}
	return {
		key: modelKey,
		label: meta?.label || modelKey,
		labelKey: meta?.label_i18n || '',
		icon: meta?.icon || '🤖',
		badgeClass: 'bg-gray-500/15 text-gray-500 border-gray-500/30',
		...(meta?.role ? { role: meta.role } : {})
	};
}

export const echoLlmCatalog = writable<LlmAuthStatusResponse | null>(null);
export const echoLlmCatalogVersion = writable<number>(0);
export const echoEffectiveBindings = writable<Record<string, any>>({});
export const echoChatSealedEngines = writable<Record<string, string>>({});

export const bumpEchoLlmCatalogVersion = (): void => {
	echoLlmCatalogVersion.update((v) => v + 1);
};

export const echoPricingRates = writable<EchoPricingRatesResponse | null>(null);

const PRICING_RATES_TTL_MS = 5 * 60 * 1000;
let _pricingRatesPromise: Promise<EchoPricingRatesResponse | null> | null = null;
let _pricingRatesLoadedAt = 0;

export const invalidateEchoPricingRates = (): void => {
	_pricingRatesLoadedAt = 0;
};

export const loadEchoPricingRates = async (
	force = false
): Promise<EchoPricingRatesResponse | null> => {
	const current = get(echoPricingRates);
	if (!force && current && Date.now() - _pricingRatesLoadedAt < PRICING_RATES_TTL_MS) {
		return current;
	}
	if (_pricingRatesPromise) {
		return _pricingRatesPromise;
	}
	const token = getEchoToken();
	if (!token) {
		return null;
	}
	_pricingRatesPromise = getEchoPricingRates(token)
		.then((res) => {
			echoPricingRates.set(res);
			_pricingRatesLoadedAt = Date.now();
			return res;
		})
		.catch(() => get(echoPricingRates))
		.finally(() => {
			_pricingRatesPromise = null;
		});
	return _pricingRatesPromise;
};

const LLM_CATALOG_TTL_MS = 15000;
let _llmCatalogFetchedAt = 0;
const _llmCatalogInFlight = new Map<string, Promise<LlmAuthStatusResponse | null>>();

export const invalidateEchoLlmCatalog = (): void => {
	_llmCatalogFetchedAt = 0;
};

export const refreshEchoLlmCatalog = async (opts?: {
	chatId?: string;
	force?: boolean;
}): Promise<LlmAuthStatusResponse | null> => {
	const rawChatId = opts?.chatId?.trim();
	const cleanChatId = rawChatId && rawChatId !== '_new' ? rawChatId : undefined;
	const force = Boolean(opts?.force);

	if (!force && !cleanChatId) {
		const current = get(echoLlmCatalog);
		if (current && Date.now() - _llmCatalogFetchedAt < LLM_CATALOG_TTL_MS) {
			return current;
		}
	}

	const inflightKey = cleanChatId || '__global__';
	const existing = _llmCatalogInFlight.get(inflightKey);
	if (existing) {
		return existing;
	}

	const token = getEchoToken();
	if (!token) {
		return null;
	}

	const req = (async (): Promise<LlmAuthStatusResponse | null> => {
		try {
			const res = await getLlmAuthStatus(token, force, cleanChatId);
			echoLlmCatalog.set(res);
			if (res?.effective_bindings) {
				echoEffectiveBindings.set(res.effective_bindings);
			}
			echoLlmCatalogVersion.update((v) => v + 1);
			if (!cleanChatId) {
				_llmCatalogFetchedAt = Date.now();
			}
			if (cleanChatId && res?.sealed_chat_engine_id) {
				const sealedEngineId = res.sealed_chat_engine_id;
				echoChatSealedEngines.update((prev) => ({
					...prev,
					[cleanChatId]: sealedEngineId
				}));
			}
			return res;
		} catch {
			return null;
		} finally {
			_llmCatalogInFlight.delete(inflightKey);
		}
	})();

	_llmCatalogInFlight.set(inflightKey, req);
	return req;
};

export type EchoTabKind =
	| 'echo-cognition'
	| 'echo-codex'
	| 'echo-browser'
	| 'echo-canvas'
	| 'echo-vault'
	| 'echo-desktop'
	| 'terminal';

export interface EchoTabOpenRequest {
	chatId: string;
	kind: EchoTabKind;
	payload?: {
		subSid?: string;
		frameId?: string;
		workspace?: string;
		file?: string;
		commitHash?: string;
		targetChatId?: string;
		showFileExplorer?: boolean;
		sessionId?: string;
		deviceId?: string;
		frameIndex?: number;
		auto?: boolean;
		mode?: 'local' | 'ssh' | 'windows';
		accountId?: string;
		name?: string;
		target?: string;
		agentLocked?: boolean;
		openSchema?: string;
		[key: string]: any;
	};
}

export interface EchoWaitTimerState {
	chat_id: string;
	duration_sec: number;
	started_at_ms: number;
	active: boolean;
}

export interface EchoCompactionStatus {
	chat_id: string;
	active: boolean;
	stage: 'preparing' | 'distilling' | 'sealing' | 'done' | string;
	model?: string | null;
	delta_turns?: number;
	keep_recent_turns?: number;
}

export const echoContextGauge = writable<EchoContextGaugePayload | null>(null);
export const echoActiveModel = writable<string | null>(null);
export const echoChatCheckpoints = writable<Record<string, EchoCompactionCheckpoint[]>>({});
export const echoCompactionStatus = writable<Record<string, EchoCompactionStatus | null>>({});
export const setEchoCompactionStatus = (chatId: string, status: EchoCompactionStatus | null) => {
	if (!chatId) return;
	echoCompactionStatus.update((all) => {
		if (!status || !status.active) {
			if (!(chatId in all)) return all;
			const next = { ...all };
			delete next[chatId];
			return next;
		}
		return { ...all, [chatId]: status };
	});
};
export const echoWaitTimers = writable<Record<string, EchoWaitTimerState | null>>({});
export const clearEchoWaitTimer = (chatId: string) => {
	if (!chatId) return;
	echoWaitTimers.update((all) => {
		if (!(chatId in all)) return all;
		const next = { ...all };
		delete next[chatId];
		return next;
	});
};
export const echoCognitionActiveCount = writable<number>(0);
export const echoCognitionRunningCount = writable<number>(0);
export const echoCognitionSnapshot = writable<EchoCognitionSnapshot | null>(null);
export const echoCognitionSelectedSubSid = writable<Record<string, string>>({});
export const echoTabOpenRequest = writable<EchoTabOpenRequest | null>(null);
export const echoCodexTarget = writable<{
	chatId: string;
	workspace?: string;
	file?: string;
	commitHash?: string;
	targetChatId?: string;
	showFileExplorer?: boolean;
} | null>(null);
export interface EchoCodexDetachedFileEvent {
	chatId: string;
	path: string;
	detachedFileIds: string[];
	ts: number;
}

export const echoCodexDetachedFile = writable<EchoCodexDetachedFileEvent | null>(null);
export const echoBrowserTarget = writable<{
	chatId: string;
	sessionId?: string;
	frameId?: string;
	frameIndex?: number;
} | null>(null);
export const echoVaultTarget = writable<{ openSchema?: string; ts?: number } | null>(null);
export const echoBrowserLiveFrames = writable<Record<string, any[]>>({});
export const echoCanvasFrames = writable<Record<string, EchoCanvasFrame[]>>({});
export const echoCanvasActiveFrame = writable<Record<string, string>>({});

export interface EchoPendingInteraction {
	id: string;
	chatId: string;
	messageId: string;
	type: string;
	data: Record<string, any>;
	deadlineAt: number | null;
}

export const echoPendingInteractions = writable<Record<string, EchoPendingInteraction[]>>({});

type EchoChatTasksListener = (chatId: string, tasks: any[]) => void;
export type EchoWmInboundFrame = { type: string; [key: string]: unknown };
export interface EchoWmConnectedInfo {
	protocol_version: number;
	client_id?: string;
	user_id?: string;
}

const _echoWmEventListeners = new Set<(frame: EchoWmInboundFrame) => void>();
const _echoWmConnectedListeners = new Set<(info: EchoWmConnectedInfo) => void>();

export function subscribeEchoWmEvents(
	listener: (frame: EchoWmInboundFrame) => void
): () => void {
	_echoWmEventListeners.add(listener);
	return () => {
		_echoWmEventListeners.delete(listener);
	};
}

export function onEchoWmConnected(
	listener: (info: EchoWmConnectedInfo) => void
): () => void {
	_echoWmConnectedListeners.add(listener);
	return () => {
		_echoWmConnectedListeners.delete(listener);
	};
}

function notifyEchoWmEventListeners(frame: EchoWmInboundFrame): void {
	for (const listener of _echoWmEventListeners) {
		try {
			listener(frame);
		} catch {
			// Isoler chaque listener WS V7
		}
	}
}

export function dispatchEchoWmFrameForTest(frame: EchoWmInboundFrame): void {
	if (frame.type === 'wm_connected') {
		const info: EchoWmConnectedInfo = {
			protocol_version: Number(frame.protocol_version ?? 1),
			client_id: typeof frame.client_id === 'string' ? frame.client_id : undefined,
			user_id: typeof frame.user_id === 'string' ? frame.user_id : undefined
		};
		for (const listener of _echoWmConnectedListeners) {
			try {
				listener(info);
			} catch {
				// Isoler chaque listener WS V7
			}
		}
	}
	notifyEchoWmEventListeners(frame);
}

export function joinEchoChatRoom(targetChatId: string): Promise<unknown> | null {
	return sendWmRpcOverWs({ action: 'chat_join', chat_id: targetChatId });
}

export function leaveEchoChatRoom(targetChatId: string): Promise<unknown> | null {
	return sendWmRpcOverWs({ action: 'chat_leave', chat_id: targetChatId });
}

export function sendEchoChatTyping(
	targetChatId: string,
	typing: boolean
): Promise<unknown> | null {
	return sendWmRpcOverWs({ action: 'chat_typing', chat_id: targetChatId, typing });
}

export function markEchoChatRead(targetChatId: string): Promise<unknown> | null {
	return sendWmRpcOverWs({ action: 'chat_read', chat_id: targetChatId });
}

const _echoChatTasksListeners = new Set<EchoChatTasksListener>();

export const subscribeEchoChatTasks = (fn: EchoChatTasksListener): (() => void) => {
	_echoChatTasksListeners.add(fn);
	return () => {
		_echoChatTasksListeners.delete(fn);
	};
};

const removeEchoPendingInteraction = (interactionId: string, chatId?: string): void => {
	if (!interactionId) return;
	echoPendingInteractions.update((all) => {
		const targetKeys = chatId ? [chatId] : Object.keys(all);
		let changed = false;
		const next = { ...all };
		for (const key of targetKeys) {
			const list = next[key];
			if (!Array.isArray(list)) continue;
			const filtered = list.filter((item) => item.id !== interactionId);
			if (filtered.length === list.length) continue;
			changed = true;
			if (filtered.length === 0) {
				delete next[key];
			} else {
				next[key] = filtered;
			}
		}
		return changed ? next : all;
	});
};

export const resolveEchoWmInteraction = async (
	interactionId: string,
	result: any
): Promise<void> => {
	if (!interactionId) return;
	removeEchoPendingInteraction(interactionId);
	try {
		await postEchoWmRpc(getEchoToken(), {
			action: 'interaction_response',
			interaction_id: interactionId,
			result
		});
	} catch (err) {
		console.warn('[ECHO] Échec envoi interaction_response WM:', err);
	}
};

export interface EchoCloneHudState {
	active: boolean;
	chatId: string;
	title: string;
	progress: number;
	step: string;
}

export const echoCloneHud = writable<EchoCloneHudState | null>(null);

const ECHO_CLONE_HUD_TIMEOUT_MS = 25000;
let echoCloneHudTimer: ReturnType<typeof setTimeout> | null = null;

function clearEchoCloneHud(): void {
	if (echoCloneHudTimer) {
		clearTimeout(echoCloneHudTimer);
		echoCloneHudTimer = null;
	}
	echoCloneHud.set(null);
}

function armEchoCloneHudTimeout(): void {
	if (echoCloneHudTimer) {
		clearTimeout(echoCloneHudTimer);
	}
	echoCloneHudTimer = setTimeout(() => {
		clearEchoCloneHud();
	}, ECHO_CLONE_HUD_TIMEOUT_MS);
}

function applyEchoCloneHudEvent(data: Record<string, any>): void {
	const action = String(data?.action || '');
	if (action === 'close') {
		clearEchoCloneHud();
		return;
	}
	const chatIdVal = String(data?.chat_id || '');
	const clampPct = (val: unknown, fallback: number): number => {
		const num = Number(val);
		return Number.isFinite(num) ? Math.max(0, Math.min(100, Math.round(num))) : fallback;
	};
	if (action === 'mount') {
		echoCloneHud.set({
			active: true,
			chatId: chatIdVal,
			title: String(data?.title || ''),
			progress: clampPct(data?.progress, 15),
			step: String(data?.step || '')
		});
		armEchoCloneHudTimeout();
		return;
	}
	if (action === 'update') {
		echoCloneHud.update((prev) => {
			if (!prev || !prev.active) {
				return {
					active: true,
					chatId: chatIdVal,
					title: String(data?.title || ''),
					progress: clampPct(data?.progress, 0),
					step: String(data?.step || '')
				};
			}
			return {
				...prev,
				chatId: chatIdVal || prev.chatId,
				progress: data?.progress !== undefined ? clampPct(data.progress, prev.progress) : prev.progress,
				step: data?.step !== undefined ? String(data.step) : prev.step
			};
		});
		armEchoCloneHudTimeout();
	}
}

export const hydrateEchoCanvasFrames = (chatId: string, rawFrames: any[]): void => {
	if (!chatId || !Array.isArray(rawFrames) || rawFrames.length === 0) return;
	const TERMINAL_STATUSES = new Set(['completed', 'killed', 'error', 'timeout']);
	echoCanvasFrames.update((all) => {
		const list = [...(all[chatId] || [])];
		for (const raw of rawFrames) {
			if (!raw || typeof raw !== 'object') continue;
			const id = String(raw.id || raw.frame_id || raw.window_id || '');
			if (!id) continue;
			const incomingUpdated = typeof raw.updated_at === 'number' ? raw.updated_at : 0;
			const idx = list.findIndex((f) => f.id === id);
			if (idx >= 0) {
				const localUpdated = typeof list[idx].updated_at === 'number' ? list[idx].updated_at! : 0;
				const isTerminalReconciliation =
					TERMINAL_STATUSES.has(String(raw.server_status || '')) &&
					!TERMINAL_STATUSES.has(String(list[idx].server_status || ''));
				if (localUpdated > incomingUpdated && !isTerminalReconciliation) continue;
				list[idx] = {
					...list[idx],
					...raw,
					id,
					src: raw.src || (raw.html ? '' : list[idx]?.src || ''),
					run_id: raw.run_id ?? list[idx].run_id ?? '',
					server_status: raw.server_status ?? list[idx].server_status ?? 'running',
					exit_code: raw.exit_code ?? list[idx].exit_code ?? null,
					updated_at: incomingUpdated || localUpdated
				};
			} else {
				list.push({
					id,
					title: raw.title || raw.name || 'Application',
					html: raw.html || raw.code || '',
					src: raw.src || '',
					width: raw.width || '100%',
					height: raw.height || '100%',
					run_id: raw.run_id || '',
					server_status: raw.server_status || 'running',
					exit_code: raw.exit_code ?? null,
					updated_at: incomingUpdated,
					created_at: Date.now(),
					options: raw.options || {}
				});
			}
		}
		return { ...all, [chatId]: list };
	});
};

export const removeEchoCanvasFrames = (chatId: string, frameIds?: string[]): void => {
	if (!chatId) return;
	const idSet = Array.isArray(frameIds) ? new Set(frameIds.map(String)) : null;
	echoCanvasFrames.update((all) => {
		const list = all[chatId] || [];
		if (list.length === 0) return all;
		if (!idSet) {
			const next = { ...all };
			delete next[chatId];
			return next;
		}
		const remaining = list.filter((f) => !idSet.has(f.id));
		if (remaining.length === 0) {
			const next = { ...all };
			delete next[chatId];
			return next;
		}
		return { ...all, [chatId]: remaining };
	});
	echoCanvasActiveFrame.update((curr) => {
		const active = curr[chatId];
		if (!active) return curr;
		if (!idSet || idSet.has(active)) {
			const next = { ...curr };
			delete next[chatId];
			return next;
		}
		return curr;
	});
};
export const echoTerminalStates = writable<Record<string, Record<string, EchoTerminalSessionInfo>>>(
	{}
);
export const echoChatRemotePermissions = writable<Record<string, EchoChatRemotePermissionsState>>(
	{}
);
export const DEFAULT_ECHO_REMOTE_PERMISSIONS: EchoRemotePermissions = {
	ssh_read: true,
	ssh_exec: false,
	sftp_ro: true,
	sftp_rw: false
};
export const echoSshTargets = writable<EchoSshTargetItem[]>([]);
export const echoDesktopDevices = writable<EchoDesktopDevice[]>([]);

let _sshTargetsInFlight: Promise<EchoSshTargetItem[]> | null = null;
let _sshTargetsFetchedAt = 0;
const SSH_TARGETS_TTL_MS = 15_000;

let _desktopDevicesInFlight: Promise<EchoDesktopDevice[]> | null = null;
let _desktopDevicesFetchedAt = 0;
const DESKTOP_DEVICES_TTL_MS = 15_000;

export const refreshEchoSshTargets = async (force = false): Promise<EchoSshTargetItem[]> => {
	const token = getEchoToken();
	if (!token) {
		echoSshTargets.set([]);
		return [];
	}
	const now = Date.now();
	if (!force && _sshTargetsFetchedAt > 0 && now - _sshTargetsFetchedAt < SSH_TARGETS_TTL_MS) {
		return get(echoSshTargets);
	}
	if (_sshTargetsInFlight) {
		return _sshTargetsInFlight;
	}
	_sshTargetsInFlight = getEchoTerminalSshTargets(token)
		.then((items) => {
			echoSshTargets.set(items);
			_sshTargetsFetchedAt = Date.now();
			return items;
		})
		.catch(() => get(echoSshTargets))
		.finally(() => {
			_sshTargetsInFlight = null;
		});
	return _sshTargetsInFlight;
};

export const probeAndStoreEchoSshTarget = async (
	accountId: string,
	chatId?: string,
	silent = true
): Promise<EchoSshHostCapabilities | null> => {
	const cleanAcc = String(accountId || '').trim();
	const cid = String(chatId || '').trim();
	const token = getEchoToken();
	if (!token || !cleanAcc) {
		return null;
	}
	try {
		const res = await probeEchoSshTarget(token, cleanAcc, cid || undefined);
		const caps = res.capabilities;
		echoSshTargets.update((items) => {
			let changed = false;
			const next = items.map((item) => {
				if (item.account_id === cleanAcc) {
					changed = true;
					return { ...item, capabilities: caps };
				}
				return item;
			});
			return changed ? next : items;
		});
		if (cid) {
			echoTerminalStates.update((all) => {
				const chatMap = all[cid];
				if (!chatMap) return all;
				let changed = false;
				const nextChatMap: Record<string, EchoTerminalSessionInfo> = {};
				for (const [sid, session] of Object.entries(chatMap)) {
					if (session && session.account_id === cleanAcc) {
						nextChatMap[sid] = {
							...session,
							capabilities: caps
						};
						changed = true;
					} else {
						nextChatMap[sid] = session;
					}
				}
				return changed ? { ...all, [cid]: nextChatMap } : all;
			});
		}
		return caps;
	} catch (err) {
		if (!silent) {
			throw err;
		}
		return null;
	}
};

export const refreshEchoChatRemotePermissions = async (
	chatId: string
): Promise<EchoChatRemotePermissionsState | null> => {
	const cid = String(chatId || '').trim();
	const token = getEchoToken();
	if (!cid || !token) {
		return null;
	}
	try {
		const state = await getEchoChatRemotePermissions(token, cid);
		echoChatRemotePermissions.update((all) => ({
			...all,
			[cid]: state
		}));
		return state;
	} catch {
		return null;
	}
};

export const refreshEchoDesktopDevices = async (force = false): Promise<EchoDesktopDevice[]> => {
	const token = getEchoToken();
	if (!token) {
		echoDesktopDevices.set([]);
		return [];
	}
	const now = Date.now();
	if (
		!force &&
		_desktopDevicesFetchedAt > 0 &&
		now - _desktopDevicesFetchedAt < DESKTOP_DEVICES_TTL_MS
	) {
		return get(echoDesktopDevices);
	}
	if (_desktopDevicesInFlight) {
		return _desktopDevicesInFlight;
	}
	_desktopDevicesInFlight = listEchoDesktopDevices(token)
		.then((items) => {
			echoDesktopDevices.set(items);
			_desktopDevicesFetchedAt = Date.now();
			return items;
		})
		.catch(() => get(echoDesktopDevices))
		.finally(() => {
			_desktopDevicesInFlight = null;
		});
	return _desktopDevicesInFlight;
};

const applyEchoDesktopStateEvent = (action: string, device?: Partial<EchoDesktopDevice>): void => {
	const deviceId = device?.device_id;
	if (!deviceId) {
		void refreshEchoDesktopDevices(true);
		return;
	}
	if (action === 'revoked') {
		echoDesktopDevices.update((list) => list.filter((item) => item.device_id !== deviceId));
		return;
	}
	const prev = get(echoDesktopDevices).find((item) => item.device_id === deviceId);
	const nextMode = device.mode !== undefined ? normalizeEchoDesktopMode(device.mode) : undefined;
	const patch: Partial<EchoDesktopDevice> = { ...device };
	if (nextMode !== undefined) {
		patch.mode = nextMode;
	}
	if (device.default_mode !== undefined) {
		patch.default_mode = normalizeEchoDesktopMode(device.default_mode);
	}
	echoDesktopDevices.update((list) => {
		const idx = list.findIndex((item) => item.device_id === deviceId);
		if (idx >= 0) {
			return list.map((item, i) => (i === idx ? ({ ...item, ...patch } as EchoDesktopDevice) : item));
		}
		return [
			{
				...patch,
				mode: normalizeEchoDesktopMode(patch.mode),
				default_mode: normalizeEchoDesktopMode(patch.default_mode)
			} as EchoDesktopDevice,
			...list
		];
	});
	if (action === 'state_sync' && prev && nextMode && prev.mode !== nextMode) {
		toast.info(
			get(i18n).t('echo.desktop.mode_changed_from_pc', {
				name: String(patch.name || prev.name || deviceId),
				mode: getEchoDesktopModeLabel(nextMode)
			})
		);
	}
};

export const requestEchoTabOpen = (
	chatId: string,
	kind: EchoTabKind,
	payload?: EchoTabOpenRequest['payload']
) => {
	if (!chatId && kind !== 'echo-vault') return;
	echoTabOpenRequest.set({ chatId, kind, payload });
};
export const echoEdgeEmbedState = writable<
	'idle' | 'probing' | 'downloading' | 'ready' | 'active' | 'incompatible'
>('idle');
export const echoEdgeEmbedProgress = writable<number>(0);
export const echoEdgeEmbedReason = writable<string>('');
export const echoEdgeEmbedReasonParams = writable<Record<string, string>>({});
export const echoEdgeEmbedDtype = writable<'fp16' | 'fp32'>('fp16');
export const ECHO_EDGE_TARGET_REPO = 'onnx-community/harrier-oss-v1-0.6b-ONNX';

// Gestionnaire refcounté des snapshots cognition via bus WS /echo/v1/wm/ws
let activeStreamChatId = '';
let activeRefCount = 0;
let cognitionRefreshTimer: ReturnType<typeof setTimeout> | null = null;
let cognitionRefreshInFlight = false;
let cognitionRefreshQueued = false;

const closeActiveStream = () => {
	if (cognitionRefreshTimer !== null) {
		clearTimeout(cognitionRefreshTimer);
		cognitionRefreshTimer = null;
	}
	cognitionRefreshQueued = false;
};

const resetCognitionStores = () => {
	echoCognitionSnapshot.set(null);
	echoCognitionActiveCount.set(0);
	echoCognitionRunningCount.set(0);
};

const applyCognitionSnapshot = (data: EchoCognitionSnapshot) => {
	if (!data || typeof data !== 'object') return;
	const threads = data.threads ?? {};
	echoCognitionSnapshot.set(data);
	echoCognitionActiveCount.set(data.active_count ?? data.total_count ?? Object.keys(threads).length);
	echoCognitionRunningCount.set(data.running_count ?? 0);
};

const runCognitionRefresh = async (chatId: string) => {
	if (!chatId || chatId !== activeStreamChatId || activeRefCount <= 0) return;
	if (cognitionRefreshInFlight) {
		cognitionRefreshQueued = true;
		return;
	}
	cognitionRefreshInFlight = true;
	try {
		await refreshCognitionSnapshot(chatId);
	} finally {
		cognitionRefreshInFlight = false;
		if (cognitionRefreshQueued && activeRefCount > 0 && activeStreamChatId === chatId) {
			cognitionRefreshQueued = false;
			scheduleCognitionRefresh(chatId, 80);
		}
	}
};

const scheduleCognitionRefresh = (chatId: string, delayMs = 80) => {
	if (!chatId || chatId !== activeStreamChatId || activeRefCount <= 0) return;
	if (delayMs <= 0) {
		if (cognitionRefreshTimer !== null) {
			clearTimeout(cognitionRefreshTimer);
			cognitionRefreshTimer = null;
		}
		void runCognitionRefresh(chatId);
		return;
	}
	if (cognitionRefreshTimer === null) {
		cognitionRefreshTimer = setTimeout(() => {
			cognitionRefreshTimer = null;
			void runCognitionRefresh(chatId);
		}, delayMs);
	}
};

export const acquireCognitionStream = (chatId: string): (() => void) => {
	if (typeof window === 'undefined') return () => {};

	const token = localStorage?.token;
	if (!chatId || !isSavedChatId(chatId) || !token) {
		closeActiveStream();
		activeStreamChatId = '';
		activeRefCount = 0;
		resetCognitionStores();
		return () => {};
	}

	const isNewOrFirst = activeStreamChatId !== chatId || activeRefCount === 0;
	if (activeStreamChatId !== chatId) {
		closeActiveStream();
		activeStreamChatId = chatId;
		activeRefCount = 0;
		resetCognitionStores();
	}

	activeRefCount += 1;
	if (isNewOrFirst) {
		scheduleCognitionRefresh(chatId, 0);
	}

	let released = false;
	return () => {
		if (released) return;
		released = true;
		if (activeStreamChatId !== chatId) return;
		activeRefCount = Math.max(0, activeRefCount - 1);
		if (activeRefCount === 0) {
			closeActiveStream();
			activeStreamChatId = '';
			resetCognitionStores();
		}
	};
};

export const refreshCognitionSnapshot = async (
	chatId: string
): Promise<EchoCognitionSnapshot | null> => {
	if (typeof window === 'undefined') return null;
	const token = getEchoToken();
	if (!token || !chatId || !isSavedChatId(chatId)) return null;

	try {
		const data = (await getEchoCognitionSnapshot(token, chatId)) as EchoCognitionSnapshot;
		if (activeStreamChatId === '' || activeStreamChatId === chatId) {
			applyCognitionSnapshot(data);
		}
		return data;
	} catch {
		return null;
	}
};

// ============================================================================
// Gestionnaire WebSocket global unique pour /echo/v1/wm/ws
// ============================================================================
const WM_RPC_TIMEOUT_MS = 10000;
const WM_RECONNECT_MAX_MS = 8000;

let wmSocket: WebSocket | null = null;
let wmSocketAuthenticated = false;
let wmReconnectTimer: ReturnType<typeof setTimeout> | null = null;
let wmReconnectAttempt = 0;
let wmActive = false;
let wmClientId = '';
let wmGetActiveChatId: () => string = () => '';

const wmPendingRpcs = new Map<
	string,
	{
		resolve: (val: any) => void;
		reject: (err: any) => void;
		timer: ReturnType<typeof setTimeout>;
	}
>();

const getOrCreateWmClientId = (): string => {
	if (!wmClientId) {
		wmClientId =
			typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
				? crypto.randomUUID()
				: `wm-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
	}
	return wmClientId;
};

const clearWmReconnectTimer = () => {
	if (wmReconnectTimer !== null) {
		clearTimeout(wmReconnectTimer);
		wmReconnectTimer = null;
	}
};

const rejectAllPendingWmRpcs = (reason: string) => {
	for (const [, entry] of wmPendingRpcs) {
		clearTimeout(entry.timer);
		entry.reject(new Error(reason));
	}
	wmPendingRpcs.clear();
};

const sendWmRpcOverWs = (payload: Record<string, any>): Promise<any> | null => {
	const sock = wmSocket;
	if (!sock || sock.readyState !== WebSocket.OPEN || !wmSocketAuthenticated) {
		return null;
	}
	const reqId =
		typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
			? crypto.randomUUID()
			: `rpc-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;

	return new Promise((resolve, reject) => {
		const timer = setTimeout(() => {
			wmPendingRpcs.delete(reqId);
			reject(new Error('WM WebSocket RPC timeout'));
		}, WM_RPC_TIMEOUT_MS);

		wmPendingRpcs.set(reqId, { resolve, reject, timer });
		try {
			sock.send(JSON.stringify({ type: 'rpc', req_id: reqId, payload }));
		} catch (err) {
			clearTimeout(timer);
			wmPendingRpcs.delete(reqId);
			reject(err);
		}
	});
};

const closeWmSocket = () => {
	clearWmReconnectTimer();
	clearEchoCloneHud();
	wmSocketAuthenticated = false;
	registerEchoWmWsTransport(null);
	rejectAllPendingWmRpcs('WM WebSocket closed');
	if (wmSocket) {
		const sock = wmSocket;
		wmSocket = null;
		sock.onopen = null;
		sock.onmessage = null;
		sock.onerror = null;
		sock.onclose = null;
		try {
			sock.close();
		} catch {
			// Ignorer les erreurs de fermeture
		}
	}
};

const openWmSocket = () => {
	if (typeof window === 'undefined' || !wmActive) return;
	const token = getEchoToken();
	if (!token) return;

	closeWmSocket();
	const wmUrl = buildEchoWsUrl('/wm/ws');
	const socket = new WebSocket(wmUrl);
	wmSocket = socket;
	wmSocketAuthenticated = false;

	socket.onopen = () => {
		if (wmSocket !== socket) return;
		socket.send(
			JSON.stringify({
				type: 'auth',
				token,
				client_id: getOrCreateWmClientId()
			})
		);
	};

	socket.onmessage = (event) => {
		if (wmSocket !== socket) return;
		try {
			const data = JSON.parse(event.data);
			if (!data || typeof data !== 'object') return;

			if (data.type === 'wm_connected') {
				wmSocketAuthenticated = true;
				wmReconnectAttempt = 0;
				registerEchoWmWsTransport(sendWmRpcOverWs);
				echoCompactionStatus.set({});
				bumpEchoLlmCatalogVersion();
				const nowMs = Date.now();
				echoPendingInteractions.update((all) => {
					let changed = false;
					const next: Record<string, EchoPendingInteraction[]> = {};
					for (const [cid, list] of Object.entries(all)) {
						const kept = list.filter(
							(item) => item.deadlineAt === null || item.deadlineAt > nowMs
						);
						if (kept.length !== list.length) changed = true;
						if (kept.length > 0) next[cid] = kept;
					}
					return changed ? next : all;
				});
				if (activeRefCount > 0 && activeStreamChatId) {
					scheduleCognitionRefresh(activeStreamChatId, 0);
				}
				const connectedInfo: EchoWmConnectedInfo = {
					protocol_version: Number(data.protocol_version ?? 1),
					client_id: typeof data.client_id === 'string' ? data.client_id : undefined,
					user_id: typeof data.user_id === 'string' ? data.user_id : undefined
				};
				for (const listener of _echoWmConnectedListeners) {
					try {
						listener(connectedInfo);
					} catch {
						// Isoler chaque listener WS V7
					}
				}
				notifyEchoWmEventListeners(data as EchoWmInboundFrame);
				return;
			}
			if (data.type === 'ping') {
				if (socket.readyState === WebSocket.OPEN) {
					socket.send('{"type":"pong"}');
				}
				return;
			}
			if (data.type === 'pong') {
				return;
			}
			if (data.type === 'rpc_ack') {
				const reqId = typeof data.req_id === 'string' ? data.req_id : '';
				if (reqId && wmPendingRpcs.has(reqId)) {
					const pending = wmPendingRpcs.get(reqId)!;
					wmPendingRpcs.delete(reqId);
					clearTimeout(pending.timer);
					if (data.error) {
						pending.reject(new Error(String(data.error)));
					} else {
						pending.resolve(data.result);
					}
				}
				return;
			}

			if (data.type === 'echo_context_gauge' && data.payload) {
				const activeCid = wmGetActiveChatId();
				const payloadCid = String(data.payload.chat_id || '').trim();
				const cleanActiveCid = String(activeCid || '').trim();
				if ((payloadCid && payloadCid === cleanActiveCid) || (!payloadCid && !cleanActiveCid)) {
					echoContextGauge.set(data.payload);
				}
			} else if (data.type === 'echo_active_model') {
				const activeCid = wmGetActiveChatId();
				if (!data.chat_id || data.chat_id === activeCid) {
					const mk =
						typeof data.model_key === 'string' && data.model_key.trim()
							? data.model_key.trim()
							: null;
					echoActiveModel.set(mk);
				}
			} else if (data.type === 'echo_context_checkpoint' && data.payload) {
				const cid = data.payload.chat_id || data.chat_id || '';
				if (cid && Array.isArray(data.payload.checkpoints)) {
					echoChatCheckpoints.update((all) => ({
						...all,
						[cid]: data.payload.checkpoints
					}));
				}
			} else if (data.type === 'echo_compaction_status' && data.payload) {
				const cid = String(data.payload.chat_id || data.chat_id || '');
				if (cid) {
					setEchoCompactionStatus(
						cid,
						data.payload.active ? (data.payload as EchoCompactionStatus) : null
					);
				}
			} else if (data.type === 'echo_open_tab') {
				const cid = data.chat_id || wmGetActiveChatId() || '';
				if ((cid || data.kind === 'echo-vault') && data.kind) {
					requestEchoTabOpen(cid, data.kind, data.payload);
				}
			} else if (data.type === 'echo_clone_hud') {
				applyEchoCloneHudEvent(data);
			} else if (data.type === 'echo_terminal_state') {
				const cid = String(data.chat_id || wmGetActiveChatId() || '');
				const term = data.terminal as EchoTerminalSessionInfo | undefined;
				const sid = term?.id;
				if (cid && sid && term) {
					echoTerminalStates.update((all) => {
						const chatMap = all[cid] ?? {};
						const prev = chatMap[sid];
						const isClosed = data.action === 'closed' || term.alive === false;
						const nextTerm: EchoTerminalSessionInfo = isClosed
							? { ...(prev || {}), ...term, alive: false, _closed: true }
							: { ...(prev || {}), ...term, _closed: false };
						return {
							...all,
							[cid]: {
								...chatMap,
								[sid]: nextTerm
							}
						};
					});
				}
			} else if (data.type === 'echo_remote_permissions') {
				const cid = String(data.chat_id || wmGetActiveChatId() || '');
				const rawPerms = data.permissions as Partial<EchoRemotePermissions> | undefined;
				if (cid && rawPerms) {
					const perms: EchoRemotePermissions = {
						...DEFAULT_ECHO_REMOTE_PERMISSIONS,
						...rawPerms
					};
					const defaults: EchoRemotePermissions = {
						...DEFAULT_ECHO_REMOTE_PERMISSIONS,
						...((data.defaults as Partial<EchoRemotePermissions> | undefined) || {})
					};
					const overridden = Boolean(data.overridden);
					echoChatRemotePermissions.update((all) => ({
						...all,
						[cid]: {
							chat_id: cid,
							permissions: perms,
							defaults,
							overridden
						}
					}));
					echoTerminalStates.update((all) => {
						const chatMap = all[cid];
						if (!chatMap) return all;
						let changed = false;
						const nextChatMap: Record<string, EchoTerminalSessionInfo> = {};
						for (const [sid, session] of Object.entries(chatMap)) {
							if (session && (session.mode === 'ssh' || sid.startsWith('ssht_'))) {
								nextChatMap[sid] = {
									...session,
									permissions: perms,
									agent_locked: !perms.ssh_exec
								};
								changed = true;
							} else {
								nextChatMap[sid] = session;
							}
						}
						return changed ? { ...all, [cid]: nextChatMap } : all;
					});
				}
			} else if (data.type === 'echo_desktop_state') {
				applyEchoDesktopStateEvent(
					String(data.action || 'updated'),
					data.device as Partial<EchoDesktopDevice> | undefined
				);
			} else if (data.type === 'echo_browser_frame') {
				const cid = data.chat_id || wmGetActiveChatId() || '';
				const frame = data.frame || data.payload || data;
				const frameKey = frame?.file_id;
				if (cid && frame && frameKey) {
					echoBrowserLiveFrames.update((all) => {
						const list = all[cid] || [];
						const idx = list.findIndex((f) => f.file_id === frameKey);
						const next =
							idx >= 0
								? list.map((f, i) => (i === idx ? { ...f, ...frame } : f))
								: [...list, frame].slice(-50);
						return { ...all, [cid]: next };
					});
				}
			} else if (data.type === 'window_mounted') {
				const cid = data.chat_id || wmGetActiveChatId() || '';
				const frame: EchoCanvasFrame = {
					id: String(data.id || data.frame_id || data.window_id || crypto.randomUUID()),
					title: data.title || data.name || 'Application',
					html: data.html || data.code || '',
					src: data.src || '',
					width: data.width || '100%',
					height: data.height || '100%',
					run_id: data.run_id || '',
					server_status: data.server_status || 'running',
					exit_code: data.exit_code ?? null,
					updated_at: typeof data.updated_at === 'number' ? data.updated_at : Date.now() / 1000,
					created_at: Date.now(),
					options: data.options || {}
				};
				if (cid) {
					echoCanvasFrames.update((all) => {
						const list = all[cid] || [];
						const idx = list.findIndex((f) => f.id === frame.id);
						if (idx >= 0) {
							const merged: EchoCanvasFrame = {
								...list[idx],
								...frame,
								src: frame.src || (frame.html ? '' : list[idx]?.src || '')
							};
							return { ...all, [cid]: list.map((f, i) => (i === idx ? merged : f)) };
						}
						return { ...all, [cid]: [...list, frame] };
					});
					echoCanvasActiveFrame.update((curr) => ({ ...curr, [cid]: frame.id }));
					requestEchoTabOpen(cid, 'echo-canvas', { frameId: frame.id, auto: data.auto ?? true });
				}
			} else if (data.type === 'echo_canvas_status') {
				const cid = data.chat_id || wmGetActiveChatId() || '';
				const wids: string[] = Array.isArray(data.window_ids)
					? data.window_ids.map(String).filter(Boolean)
					: [];
				const runId = data.run_id || '';
				if (cid && (wids.length > 0 || runId)) {
					const serverStatus = data.server_status || 'completed';
					const exitCode = data.exit_code ?? null;
					echoCanvasFrames.update((all) => {
						const list = all[cid] || [];
						if (list.length === 0) return all;
						const next = list.map((f) => {
							const matchesWid = wids.length > 0 && wids.includes(f.id) && (!runId || !f.run_id || f.run_id === runId);
							const matchesRun = Boolean(runId) && f.run_id === runId;
							if (matchesWid || matchesRun) {
								return {
									...f,
									server_status: serverStatus,
									exit_code: exitCode
								};
							}
							return f;
						});
						return { ...all, [cid]: next };
					});
				}
			} else if (data.type === 'echo_wait_timer') {
				const cid = data.chat_id || wmGetActiveChatId() || '';
				if (cid) {
					if (data.active === false || !(Number(data.duration_sec) > 0)) {
						clearEchoWaitTimer(cid);
					} else {
						echoWaitTimers.update((all) => ({
							...all,
							[cid]: {
								chat_id: cid,
								duration_sec: Number(data.duration_sec),
								started_at_ms: Number(data.started_at_ms) || Date.now(),
								active: true
							}
						}));
					}
				}
			} else if (data.type === 'echo_cognition_update') {
				const cid = String(data.chat_id || '');
				if (cid && activeRefCount > 0 && cid === activeStreamChatId) {
					scheduleCognitionRefresh(cid, 80);
				}
			} else if (data.type === 'echo_channel_invite') {
				const cid = String(data.channel_id || '');
				const act = String(data.action || '');
				if (cid && (act === 'removed' || act === 'deleted')) {
					echoActiveChannelStates.update((all) => {
						if (!(cid in all)) return all;
						const next = { ...all };
						delete next[cid];
						return next;
					});
					echoPartnerWhispers.update((all) => {
						if (!(cid in all)) return all;
						const next = { ...all };
						delete next[cid];
						return next;
					});
				}
				void refreshEchoChannels();
				if (typeof window !== 'undefined') {
					window.dispatchEvent(new CustomEvent('echo:channel-invite', { detail: data }));
				}
			} else if (data.type === 'echo_channel_state') {
				const cid = String(data.chat_id || data.state?.channel_id || '');
				if (cid && data.state && typeof data.state === 'object') {
					const incoming = data.state as EchoChannelState;
					echoActiveChannelStates.update((all) => {
						const prev = all[cid];
						let mergedMyMember = incoming.my_member ?? prev?.my_member ?? null;
						if (!incoming.my_member && prev?.my_member && Array.isArray(incoming.members)) {
							const matched = incoming.members.find(
								(m) => m.user_id === prev.my_member?.user_id
							);
							if (matched) {
								mergedMyMember = {
									...prev.my_member,
									role: matched.role,
									status: matched.status,
									echo_number: matched.echo_number,
									is_echo_active: matched.is_echo_active
								};
							}
						}
						return {
							...all,
							[cid]: {
								...incoming,
								my_member: mergedMyMember
							}
						};
					});
					echoChannelsList.update((list) =>
						list.map((item) => {
							if (item.channel_id !== cid) return item;
							const joinedCount = Array.isArray(incoming.members)
								? incoming.members.filter((m) => m.status === 'joined').length
								: item.member_count;
							return {
								...item,
								title: incoming.title || item.title,
								echo0_mode: incoming.echo0_config?.echo0_mode ?? item.echo0_mode,
								member_count: joinedCount,
								updated_at: incoming.updated_at ?? item.updated_at
							};
						})
					);
				}
			} else if (data.type === 'echo_channel_activity') {
				const cid = String(data.channel_id || '');
				if (cid) {
					const isOpenAndVisible =
						get(chatId) === cid &&
						(typeof document === 'undefined' || document.visibilityState === 'visible');
					if (isOpenAndVisible) {
						// Canal ouvert et visible : le serveur doit avancer le curseur de lecture.
						void clearEchoChannelUnread(cid, true);
					} else {
						echoChannelsList.update((list) =>
							list.map((item) =>
								item.channel_id !== cid
									? item
									: {
											...item,
											unread: true,
											mention_unread: Boolean(item.mention_unread) || Boolean(data.mentioned),
											last_message_at: (data.last_message_at as number | undefined) ?? item.last_message_at
										}
							)
						);
					}
				}
			} else if (data.type === 'echo_toast') {
				const level = String(data.level ?? 'info').toLowerCase();
				const content = String(data.content ?? '');
				if (content) {
					if (level === 'success') toast.success(content);
					else if (level === 'error') toast.error(content);
					else if (level === 'warning' || level === 'warn') toast.warning(content);
					else toast.info(content);
				}
			} else if (data.type === 'echo_chat_tasks') {
				const cid = String(data.chat_id || '');
				const tasks = Array.isArray(data.tasks) ? data.tasks : [];
				_echoChatTasksListeners.forEach((fn) => fn(cid, tasks));
			} else if (data.type === 'echo_chat_pending_approval') {
				if (data.chat_id) {
					setChatPendingApproval(
						String(data.chat_id),
						Boolean(data.pending_approval),
						typeof data.active === 'boolean' ? data.active : undefined
					);
				}
			} else if (data.type === 'echo_interaction_request') {
				const interactionType = String(data.interaction_type || '');
				const iid = String(data.interaction_id || '');
				if (interactionType === 'echo:print_message') {
					const reqCid = String(data.chat_id || '');
					if (!reqCid || reqCid === wmGetActiveChatId()) {
						Promise.resolve()
							.then(() =>
								printIsolatedElement(
									String(data.data?.selector || ''),
									get(i18n).t('echo.lib.ui.print_container_not_found')
								)
							)
							.then(
								(res) => resolveEchoWmInteraction(iid, res),
								(err) =>
									resolveEchoWmInteraction(iid, {
										success: false,
										error: err instanceof Error ? err.message : String(err)
									})
							);
					}
				} else {
					const cid = String(data.chat_id || wmGetActiveChatId() || '');
					if (cid && iid) {
						const remMs =
							typeof data.data?.remaining_ms === 'number'
								? data.data.remaining_ms
								: typeof data.data?.timeout_ms === 'number'
									? data.data.timeout_ms
									: typeof data.timeout_ms === 'number'
										? data.timeout_ms
										: null;
						const deadlineAt = remMs && remMs > 0 ? Date.now() + remMs : null;
						const nextItem: EchoPendingInteraction = {
							id: iid,
							chatId: cid,
							messageId: String(data.message_id || ''),
							type: interactionType,
							data: data.data && typeof data.data === 'object' ? data.data : {},
							deadlineAt
						};
						echoPendingInteractions.update((all) => {
							const list = all[cid] || [];
							const idx = list.findIndex((item) => item.id === iid);
							const updated =
								idx >= 0
									? list.map((item, i) => (i === idx ? nextItem : item))
									: [...list, nextItem];
							return { ...all, [cid]: updated };
						});
					}
				}
			} else if (data.type === 'echo_interaction_done') {
				removeEchoPendingInteraction(
					String(data.interaction_id || ''),
					data.chat_id ? String(data.chat_id) : undefined
				);
			} else if (data.type === 'echo_channel_whisper') {
				const cid = String(data.channel_id || '');
				if (cid) {
					echoPartnerWhispers.update((all) => ({
						...all,
						[cid]: (data.whisper as EchoPartnerWhisper) ?? null
					}));
				}
			}
			// Clause ouverte V7 : diffuser toute trame entrante (incl. 10 nouvelles trames S->C et request:elicitation)
			notifyEchoWmEventListeners(data as EchoWmInboundFrame);
		} catch {
			// Ignorer les trames JSON malformées
		}
	};

	socket.onerror = () => {
		if (wmSocket === socket && socket.readyState !== WebSocket.CLOSED && socket.readyState !== WebSocket.CLOSING) {
			try {
				socket.close();
			} catch {
				// Ignorer
			}
		}
	};

	socket.onclose = () => {
		if (wmSocket !== socket) return;
		wmSocket = null;
		wmSocketAuthenticated = false;
		registerEchoWmWsTransport(null);
		rejectAllPendingWmRpcs('WM WebSocket disconnected');
		if (wmActive) {
			clearWmReconnectTimer();
			const baseDelay = Math.min(1000 * Math.pow(2, wmReconnectAttempt), WM_RECONNECT_MAX_MS);
			const jitter = Math.floor(Math.random() * 401);
			wmReconnectAttempt += 1;
			wmReconnectTimer = setTimeout(() => {
				wmReconnectTimer = null;
				if (wmActive) {
					openWmSocket();
				}
			}, baseDelay + jitter);
		}
	};
};

export const stopEchoWmStream = (): void => {
	wmActive = false;
	wmReconnectAttempt = 0;
	_llmCatalogFetchedAt = 0;
	_llmCatalogInFlight.clear();
	echoPendingInteractions.set({});
	closeWmSocket();
};

export const startEchoWmStream = (getActiveChatId: () => string): (() => void) => {
	if (typeof window === 'undefined') return () => {};
	wmGetActiveChatId = getActiveChatId;
	const token = getEchoToken();
	if (!token) {
		stopEchoWmStream();
		return () => {};
	}

	wmActive = true;
	if (!wmSocket || wmSocket.readyState === WebSocket.CLOSED || wmSocket.readyState === WebSocket.CLOSING) {
		openWmSocket();
	}

	return () => {
		stopEchoWmStream();
	};
};

// Gestionnaire singleton WebGPU Edge Embedding (/ws/edge-embed)
const EDGE_MIN_BUFFER_BYTES = 134217728; // 128 Mo
const EDGE_PROBE_TIMEOUT_MS = 3500;
const EDGE_WS_RECONNECT_MS = 5000;

let edgeActive = false;
let edgeWs: WebSocket | null = null;
let edgeReconnectTimer: ReturnType<typeof setTimeout> | null = null;
let edgeClientId = '';
let edgeTokenizer: any = null;
let edgeModel: any = null;
let edgeInitPromise: Promise<void> | null = null;
let edgeVisibilityBound = false;

const makeEdgeClientId = (): string => {
	try {
		if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
			return crypto.randomUUID();
		}
	} catch {
		// fallback
	}
	return 'edge-' + Math.random().toString(36).slice(2) + '-' + Date.now().toString(36);
};

const withEdgeTimeout = <T>(promise: Promise<T>, ms: number, label: string): Promise<T> => {
	return new Promise<T>((resolve, reject) => {
		const timer = setTimeout(() => {
			reject(new Error(`Timeout WebGPU (${label}, ${ms} ms)`));
		}, ms);
		promise.then(
			(val) => {
				clearTimeout(timer);
				resolve(val);
			},
			(err) => {
				clearTimeout(timer);
				reject(err);
			}
		);
	});
};

const buildEdgeWsUrl = (): string => {
	const protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
	const token = getEchoToken();
	const tokenParam = token ? `&token=${encodeURIComponent(token)}` : '';
	return `${protocol}//${location.host}/ws/edge-embed?client_id=${encodeURIComponent(edgeClientId)}${tokenParam}`;
};

const notifyEdgeBackendIncompatible = (reason: string): void => {
	if (typeof window === 'undefined') return;
	try {
		const quickWs = new WebSocket(buildEdgeWsUrl());
		quickWs.onopen = () => {
			try {
				quickWs.send(JSON.stringify({ type: 'incompatible', reason }));
			} catch {
				// ignore
			}
			setTimeout(() => {
				try {
					quickWs.close();
				} catch {
					// ignore
				}
			}, 150);
		};
		quickWs.onerror = () => {
			try {
				quickWs.close();
			} catch {
				// ignore
			}
		};
	} catch {
		// ignore
	}
};

const probeEchoWebGPU = async (): Promise<{
	compatible: boolean;
	dtype?: 'fp16' | 'fp32';
	reason?: string;
	reasonParams?: Record<string, string>;
}> => {
	if (typeof window === 'undefined' || !window.isSecureContext) {
		return {
			compatible: false,
			reason: 'echo.edge.reason_insecure_context',
			reasonParams: {}
		};
	}
	if (typeof navigator === 'undefined' || !(navigator as any).gpu) {
		return {
			compatible: false,
			reason: 'echo.edge.reason_not_exposed',
			reasonParams: {}
		};
	}

	const gpu = (navigator as any).gpu;
	let adapter: any = null;
	let lastErr: string | undefined;

	try {
		adapter = await withEdgeTimeout(
			gpu.requestAdapter({ powerPreference: 'high-performance' }),
			EDGE_PROBE_TIMEOUT_MS,
			'requestAdapter(high-performance)'
		);
	} catch (e: any) {
		lastErr = e?.message;
		adapter = null;
	}

	if (!adapter) {
		try {
			adapter = await withEdgeTimeout(
				gpu.requestAdapter(),
				EDGE_PROBE_TIMEOUT_MS,
				'requestAdapter()'
			);
		} catch (e: any) {
			return {
				compatible: false,
				reason: e?.message || lastErr || 'echo.edge.reason_adapter_error',
				reasonParams: {}
			};
		}
	}

	if (!adapter) {
		return {
			compatible: false,
			reason: lastErr || 'echo.edge.reason_adapter_denied',
			reasonParams: {}
		};
	}

	if (adapter.isFallbackAdapter || (adapter.info && adapter.info.isFallbackAdapter)) {
		return {
			compatible: false,
			reason: 'echo.edge.reason_fallback_rejected',
			reasonParams: {}
		};
	}

	const hasFp16 = Boolean(adapter.features && adapter.features.has('shader-f16'));
	const dtype: 'fp16' | 'fp32' = hasFp16 ? 'fp16' : 'fp32';

	const limits = adapter.limits || {};
	if (
		(limits.maxBufferSize && limits.maxBufferSize < EDGE_MIN_BUFFER_BYTES) ||
		(limits.maxStorageBufferBindingSize &&
			limits.maxStorageBufferBindingSize < EDGE_MIN_BUFFER_BYTES)
	) {
		return {
			compatible: false,
			reason: 'echo.edge.reason_vram_limits',
			reasonParams: {}
		};
	}

	try {
		const device: any = await withEdgeTimeout(
			adapter.requestDevice({ requiredFeatures: hasFp16 ? ['shader-f16'] : [] }),
			EDGE_PROBE_TIMEOUT_MS,
			'requestDevice'
		);
		if (!device) {
			return {
				compatible: false,
				reason: 'echo.edge.reason_device_denied',
				reasonParams: {}
			};
		}
		device.destroy();
	} catch (e: any) {
		return {
			compatible: false,
			reason: 'echo.edge.reason_device_failed',
			reasonParams: { dtype, error: e?.message || '' }
		};
	}

	return { compatible: true, dtype };
};

const clearEdgeReconnectTimer = (): void => {
	if (edgeReconnectTimer !== null) {
		clearTimeout(edgeReconnectTimer);
		edgeReconnectTimer = null;
	}
};

const closeEdgeWebSocket = (): void => {
	clearEdgeReconnectTimer();
	if (edgeWs) {
		const sock = edgeWs;
		edgeWs = null;
		try {
			sock.onopen = null;
			sock.onmessage = null;
			sock.onerror = null;
			sock.onclose = null;
			sock.close();
		} catch {
			// ignore
		}
	}
};

const openEdgeWebSocket = (): void => {
	if (!edgeActive || typeof window === 'undefined') return;
	closeEdgeWebSocket();

	const sock = new WebSocket(buildEdgeWsUrl());
	edgeWs = sock;

	sock.onopen = () => {
		if (!edgeActive || edgeWs !== sock) {
			try {
				sock.close();
			} catch {
				// ignore
			}
			return;
		}
		try {
			sock.send(JSON.stringify({ type: 'ready' }));
			if (typeof document !== 'undefined' && !document.hidden) {
				sock.send(JSON.stringify({ type: 'visibility', state: 'active' }));
			}
		} catch {
			// ignore
		}
		echoEdgeEmbedState.set('ready');
	};

	sock.onmessage = async (event) => {
		if (!edgeActive || edgeWs !== sock) return;
		try {
			const payload = JSON.parse(event.data);
			if (payload.type === 'embed' && payload.texts && payload.request_id) {
				if (!edgeTokenizer || !edgeModel) return;
				echoEdgeEmbedState.set('active');
				const texts = Array.isArray(payload.texts) ? payload.texts : [payload.texts];
				const inputs = edgeTokenizer(texts, { padding: true, truncation: true });
				const outputs = await edgeModel(inputs);
				if (!edgeActive || edgeWs !== sock) return;

				const tensor =
					outputs.sentence_embedding || outputs.last_hidden_state || Object.values(outputs)[0];
				const dims = tensor.dims;
				const batchSize = dims[0];
				const is3D = dims.length >= 3;
				const seqLen = is3D ? dims[1] : 1;
				const embedDim = is3D ? dims[2] : dims[1];

				const embeddings: number[][] = [];
				for (let i = 0; i < batchSize; i++) {
					const vecStart = is3D ? i * seqLen * embedDim : i * embedDim;
					const vecEnd = vecStart + embedDim;
					const vector = tensor.data.slice(vecStart, vecEnd);

					let sumSq = 0;
					for (let j = 0; j < embedDim; j++) sumSq += vector[j] * vector[j];
					const norm = Math.sqrt(sumSq) || 1;

					const normVec = new Array(embedDim);
					for (let j = 0; j < embedDim; j++) {
						const val = Number(vector[j]);
						normVec[j] = (isNaN(val) ? 0 : val) / norm;
					}
					embeddings.push(normVec);
				}

				if (sock.readyState === WebSocket.OPEN) {
					sock.send(
						JSON.stringify({
							type: 'result',
							request_id: payload.request_id,
							embedding: embeddings
						})
					);
				}
				echoEdgeEmbedState.set('ready');
			}
		} catch (e: any) {
			console.error('Erreur traitement embedding WebGPU:', e);
			if (edgeActive) {
				echoEdgeEmbedState.set('ready');
			}
		}
	};

	sock.onerror = (e) => {
		console.warn('Erreur WebSocket Edge Embed:', e);
	};

	sock.onclose = () => {
		if (edgeWs === sock) {
			edgeWs = null;
		}
		if (edgeActive && edgeModel && edgeTokenizer && edgeReconnectTimer === null) {
			edgeReconnectTimer = setTimeout(() => {
				edgeReconnectTimer = null;
				if (edgeActive && edgeModel && edgeTokenizer) {
					openEdgeWebSocket();
				}
			}, EDGE_WS_RECONNECT_MS);
		}
	};
};

const handleEdgeVisibilityChange = (): void => {
	if (!edgeActive) return;
	if (edgeWs && edgeWs.readyState === WebSocket.OPEN) {
		try {
			const state = document.hidden ? 'idle' : 'active';
			edgeWs.send(JSON.stringify({ type: 'visibility', state }));
		} catch {
			// ignore
		}
		return;
	}
	if (typeof document !== 'undefined' && !document.hidden && !edgeWs && edgeModel && edgeTokenizer) {
		openEdgeWebSocket();
	}
};

export const stopEchoEdgeEmbedding = (): void => {
	edgeActive = false;
	if (typeof document !== 'undefined' && edgeVisibilityBound) {
		document.removeEventListener('visibilitychange', handleEdgeVisibilityChange);
		edgeVisibilityBound = false;
	}
	closeEdgeWebSocket();
};

export const echoOpenSecondaryTabsCount = writable<number>(0);

export const isTrueMobileDevice = (): boolean => {
	if (typeof navigator === 'undefined') return false;
	if ((navigator as any).userAgentData?.mobile) return true;
	return /Android|webOS|iPhone|iPad|iPod|BlackBerry|IEMobile|Opera Mini|Mobile/i.test(
		navigator.userAgent || ''
	);
};

export const computeClampedPopoverStyle = (
	anchorEl: HTMLElement | null,
	preferredWidthPx: number = 352,
	marginPx: number = 12
): string => {
	if (typeof window === 'undefined' || !anchorEl) {
		return `width: ${preferredWidthPx}px;`;
	}
	const vw = window.innerWidth || document.documentElement?.clientWidth || preferredWidthPx;
	const width = Math.round(Math.min(preferredWidthPx, Math.max(240, vw - marginPx * 2)));
	const rect = anchorEl.getBoundingClientRect();
	const minLeft = marginPx;
	const maxLeft = Math.max(marginPx, vw - marginPx - width);
	const centeredLeft = rect.left + rect.width / 2 - width / 2;
	const desiredViewportLeft = Math.min(Math.max(centeredLeft, minLeft), maxLeft);
	const relativeLeft = Math.round(desiredViewportLeft - rect.left);
	return `width: ${width}px; left: ${relativeLeft}px; right: auto;`;
};

export const startEchoEdgeEmbedding = (_isMobile: () => boolean = () => false): (() => void) => {
	if (typeof window === 'undefined') return () => {};
	if (edgeActive || edgeInitPromise) {
		return () => stopEchoEdgeEmbedding();
	}

	if (isTrueMobileDevice()) {
		echoEdgeEmbedState.set('incompatible');
		echoEdgeEmbedReasonParams.set({});
		echoEdgeEmbedReason.set('echo.edge.reason_mobile_detected');
		return () => {};
	}

	edgeActive = true;
	if (!edgeClientId) {
		edgeClientId = makeEdgeClientId();
	}

	if (typeof document !== 'undefined' && !edgeVisibilityBound) {
		document.addEventListener('visibilitychange', handleEdgeVisibilityChange);
		edgeVisibilityBound = true;
	}

	echoEdgeEmbedState.set('probing');
	echoEdgeEmbedProgress.set(0);
	echoEdgeEmbedReasonParams.set({});
	echoEdgeEmbedReason.set('');

	edgeInitPromise = (async () => {
		let currentState: 'probing' | 'downloading' | 'ready' | 'incompatible' = 'probing';
		try {
			const probe = await probeEchoWebGPU();
			if (!edgeActive) return;

			if (!probe.compatible) {
				const reason = probe.reason || 'echo.edge.reason_incompatible';
				currentState = 'incompatible';
				echoEdgeEmbedReasonParams.set(probe.reasonParams || {});
				echoEdgeEmbedReason.set(reason);
				echoEdgeEmbedState.set('incompatible');
				notifyEdgeBackendIncompatible(reason);
				return;
			}

			const chosenDtype = probe.dtype || 'fp16';
			echoEdgeEmbedDtype.set(chosenDtype);
			currentState = 'downloading';
			echoEdgeEmbedState.set('downloading');
			echoEdgeEmbedProgress.set(0);

			if (!edgeTokenizer || !edgeModel) {
				const transformers: any = await import('@huggingface/transformers');
				if (!edgeActive) return;

				if (transformers?.env) {
					transformers.env.allowLocalModels = false;
					if (transformers.env.backends?.onnx?.wasm) {
						transformers.env.backends.onnx.wasm.wasmPaths = '/wasm/';
					}
				}

				if (!edgeTokenizer) {
					edgeTokenizer = await transformers.AutoTokenizer.from_pretrained(ECHO_EDGE_TARGET_REPO);
					if (!edgeActive) return;
				}

				if (!edgeModel) {
					edgeModel = await transformers.AutoModel.from_pretrained(ECHO_EDGE_TARGET_REPO, {
						device: 'webgpu',
						dtype: chosenDtype,
						progress_callback: (x: any) => {
							if (!edgeActive) return;
							if (x.status === 'downloading' || x.status === 'progress') {
								const pct = x.total ? Math.round((x.loaded / x.total) * 100) : 0;
								echoEdgeEmbedProgress.set(pct);
							}
						}
					});
					if (!edgeActive) return;
				}
			}

			echoEdgeEmbedProgress.set(100);
			echoEdgeEmbedReasonParams.set({});
			echoEdgeEmbedReason.set('');
			currentState = 'ready';
			echoEdgeEmbedState.set('ready');

			openEdgeWebSocket();
		} catch (err: any) {
			if (!edgeActive) return;
			console.warn('Échec initialisation Edge Embedding WebGPU:', err);
			const reason = err?.message || 'echo.edge.reason_init_failed';
			currentState = 'incompatible';
			echoEdgeEmbedReasonParams.set({});
			echoEdgeEmbedReason.set(reason);
			echoEdgeEmbedState.set('incompatible');
			notifyEdgeBackendIncompatible(reason);
		} finally {
			edgeInitPromise = null;
			if (!edgeActive && currentState === 'probing') {
				echoEdgeEmbedState.set('idle');
			}
		}
	})();

	return () => {
		stopEchoEdgeEmbedding();
	};
};

// ============================================================================
// Stores & Synchronisation Temps Réel — Canaux ECHO Multi-Utilisateurs
// ============================================================================
export const echoChannelsList = writable<EchoChannelSummary[]>([]);
export const echoChannelInvites = writable<EchoChannelInviteItem[]>([]);
export const echoActiveChannelStates = writable<Record<string, EchoChannelState>>({});
export const echoPartnerWhispers = writable<Record<string, EchoPartnerWhisper | null>>({});

let _channelsRefreshInFlight: Promise<{
	channels: EchoChannelSummary[];
	invites: EchoChannelInviteItem[];
} | null> | null = null;

export const refreshEchoChannels = async (
	tokenOverride?: string
): Promise<{ channels: EchoChannelSummary[]; invites: EchoChannelInviteItem[] } | null> => {
	const token = tokenOverride ?? getEchoToken();
	if (!token) {
		echoChannelsList.set([]);
		echoChannelInvites.set([]);
		return null;
	}
	if (_channelsRefreshInFlight) {
		return _channelsRefreshInFlight;
	}
	_channelsRefreshInFlight = listEchoChannels(token)
		.then((res) => {
			const channels = Array.isArray(res?.channels) ? res.channels : [];
			const invites = Array.isArray(res?.invites) ? res.invites : [];
			echoChannelsList.set(channels);
			echoChannelInvites.set(invites);
			return { channels, invites };
		})
		.catch(() => null)
		.finally(() => {
			_channelsRefreshInFlight = null;
		});
	return _channelsRefreshInFlight;
};

// Retire les indicateurs non-lu/cité (optimiste) puis avance le curseur de lecture serveur.
// Sans `force`, aucun appel n'est émis si le canal n'a aucun indicateur actif.
export const clearEchoChannelUnread = async (
	channelId: string,
	force = false
): Promise<void> => {
	const cid = (channelId || '').trim();
	if (!cid) return;
	const entry = get(echoChannelsList).find((c) => c.channel_id === cid);
	if (!force && !(entry?.unread || entry?.mention_unread)) return;
	if (entry?.unread || entry?.mention_unread) {
		echoChannelsList.update((list) =>
			list.map((item) =>
				item.channel_id === cid ? { ...item, unread: false, mention_unread: false } : item
			)
		);
	}
	const token = getEchoToken();
	try {
		await markEchoChannelRead(token, cid);
	} catch (error) {
		console.debug('[ECHO] markEchoChannelRead ignoré', error);
	}
};

export const refreshEchoChannelState = async (
	channelId: string,
	tokenOverride?: string
): Promise<EchoChannelState | null> => {
	const cid = (channelId || '').trim();
	const token = tokenOverride ?? getEchoToken();
	if (!cid || !isSavedChatId(cid)) return null;
	try {
		const state = await getEchoChannelState(token, cid);
		if (state && typeof state === 'object') {
			echoActiveChannelStates.update((all) => ({ ...all, [cid]: state }));
		}
		return state;
	} catch {
		return null;
	}
};
