<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 -->
<script lang="ts">
	import { onMount, onDestroy, tick, getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as i18nType } from 'i18next';
	import { toast } from 'svelte-sonner';
	import {
		postEchoSubagentControl,
		postEchoSubagentMessage,
		type EchoSubagentControlAction
	} from '$lib/apis/echo';
	import {
		acquireCognitionStream,
		echoCognitionSelectedSubSid,
		echoCognitionSnapshot,
		getEchoModelBadge,
		refreshCognitionSnapshot,
		type EchoCognitionGroup,
		type EchoCognitionQueuedMsg,
		type EchoCognitionStep,
		type EchoCognitionToolCall
	} from '$lib/stores/echo';
	import { isSavedChatId } from '$lib/utils/chatId';
	import EchoSpinner from '$lib/components/echo/ui/EchoSpinner.svelte';

	export let chatId: string = '';

	const i18n: Writable<i18nType> = getContext('i18n');

	let mounted = false;
	let boundChatId = '';
	let releaseStream: (() => void) | null = null;
	let initialLoading = false;
	let refreshing = false;
	let activeTab: 'threads' | 'tools' = 'threads';
	let composerText = '';
	let sending = false;
	let controlActionPending: EchoSubagentControlAction | null = null;
	let feedContainer: HTMLDivElement | null = null;
	let lastScrolledKey = '';

	let selectedGroupId = '';
	let participantFilter = 'all';
	let selectedTargetSids: string[] = [];
	let toolsScope: 'all' | 'orchestrator' | 'subagents' | 'group' = 'all';
	let autoFollow = true;
	let manualPause = false;
	let isProgrammaticScroll = false;
	let pausedAtStepCount = 0;
	let pausedNewSteps = 0;

	let composerTextareaEl: HTMLTextAreaElement | null = null;
	let atMenuOpen = false;
	let atQuery = '';
	let atTriggerStart = -1;
	let atSelectedIdx = 0;
	let explicitlyMentionedSids: string[] = [];
	let lastTrackedGroupId = '';
	let nowSec = Math.floor(Date.now() / 1000);
	let purgeClockInterval: ReturnType<typeof setInterval> | null = null;

	const syncChatStream = async (cid: string) => {
		const normalized = cid && isSavedChatId(cid) ? cid : '';
		if (normalized === boundChatId) return;

		if (releaseStream) {
			releaseStream();
			releaseStream = null;
		}
		boundChatId = normalized;
		selectedGroupId = '';
		participantFilter = 'all';
		selectedTargetSids = [];
		toolsScope = 'all';
		autoFollow = true;
		manualPause = false;
		pausedNewSteps = 0;

		if (!normalized) {
			initialLoading = false;
			return;
		}

		initialLoading = !$echoCognitionSnapshot || $echoCognitionSnapshot.chat_id !== normalized;
		releaseStream = acquireCognitionStream(normalized);
		await refreshCognitionSnapshot(normalized);
		initialLoading = false;
	};

	onMount(() => {
		mounted = true;
		void syncChatStream(chatId);
		purgeClockInterval = setInterval(() => {
			nowSec = Math.floor(Date.now() / 1000);
		}, 30000);
	});

	$: if (mounted) {
		void syncChatStream(chatId);
	}

	onDestroy(() => {
		if (purgeClockInterval) {
			clearInterval(purgeClockInterval);
			purgeClockInterval = null;
		}
		if (releaseStream) {
			releaseStream();
			releaseStream = null;
		}
		boundChatId = '';
	});

	const handleManualRefresh = async () => {
		if (!chatId || !isSavedChatId(chatId) || refreshing) return;
		refreshing = true;
		try {
			await refreshCognitionSnapshot(chatId);
		} finally {
			refreshing = false;
		}
	};

	$: snapshot = $echoCognitionSnapshot;
	$: threads = snapshot?.threads ?? {};
	$: threadMeta = snapshot?.thread_meta ?? {};
	$: queuedMap = snapshot?.queued_messages ?? {};
	$: toolCalls = snapshot?.tool_calls ?? [];

	const getThreadUpdatedAt = (sid: string): number => {
		const metaTs = Number(threadMeta[sid]?.updated_at ?? 0) || 0;
		const steps = threads[sid] ?? [];
		const lastStepTs = steps.length > 0 ? Number(steps[steps.length - 1]?.updated_at ?? 0) || 0 : 0;
		return Math.max(metaTs, lastStepTs);
	};

	$: sortedSubSids = Array.from(new Set([...Object.keys(threads), ...Object.keys(threadMeta)])).sort(
		(a, b) => {
			const aPurged = threadMeta[a]?.status === 'purged' ? 1 : 0;
			const bPurged = threadMeta[b]?.status === 'purged' ? 1 : 0;
			if (aPurged !== bPurged) return aPurged - bPurged;
			const aRunning = threadMeta[a]?.status === 'running' ? 1 : 0;
			const bRunning = threadMeta[b]?.status === 'running' ? 1 : 0;
			if (aRunning !== bRunning) return bRunning - aRunning;
			return getThreadUpdatedAt(b) - getThreadUpdatedAt(a);
		}
	);

	const isStepPendingTools = (step?: EchoCognitionStep | null): boolean => {
		if (!step) return false;
		if (Array.isArray(step.pending_tool_calls)) return step.pending_tool_calls.length > 0;
		return Boolean(step.pending_tool_calls);
	};

	interface StatusUiSpec {
		labelKey: string;
		shortLabelKey: string;
		badgeClass: string;
		dotClass: string;
		pulse: boolean;
	}

	const STATUS_UI_MAP: Record<string, StatusUiSpec> = {
		running: {
			labelKey: 'echo.cognition.status_running',
			shortLabelKey: 'echo.cognition.status_running_short',
			badgeClass: 'bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 border-emerald-500/30',
			dotClass: 'bg-emerald-500',
			pulse: true
		},
		suspended_checkpoint: {
			labelKey: 'echo.cognition.status_suspended_checkpoint',
			shortLabelKey: 'echo.cognition.status_suspended_checkpoint_short',
			badgeClass: 'bg-amber-500/15 text-amber-700 dark:text-amber-300 border-amber-500/30',
			dotClass: 'bg-amber-500',
			pulse: false
		},
		suspended_pare_alert: {
			labelKey: 'echo.cognition.status_suspended_pare_alert',
			shortLabelKey: 'echo.cognition.status_suspended_pare_alert_short',
			badgeClass: 'bg-red-500/15 text-red-700 dark:text-red-300 border-red-500/30',
			dotClass: 'bg-red-500',
			pulse: false
		},
		pending_question: {
			labelKey: 'echo.cognition.status_pending_question',
			shortLabelKey: 'echo.cognition.status_pending_question_short',
			badgeClass: 'bg-amber-500/15 text-amber-800 dark:text-amber-300 border-amber-500/40',
			dotClass: 'bg-amber-500',
			pulse: true
		},
		suspended: {
			labelKey: 'echo.cognition.status_suspended',
			shortLabelKey: 'echo.cognition.status_suspended_short',
			badgeClass: 'bg-slate-500/15 text-slate-700 dark:text-slate-300 border-slate-500/30',
			dotClass: 'bg-slate-400',
			pulse: false
		},
		killed: {
			labelKey: 'echo.cognition.status_killed',
			shortLabelKey: 'echo.cognition.status_killed_short',
			badgeClass: 'bg-rose-500/15 text-rose-700 dark:text-rose-300 border-rose-500/30',
			dotClass: 'bg-rose-500',
			pulse: false
		},
		error: {
			labelKey: 'echo.common.error',
			shortLabelKey: 'echo.cognition.status_error_short',
			badgeClass: 'bg-red-600/15 text-red-700 dark:text-red-300 border-red-600/30',
			dotClass: 'bg-red-600',
			pulse: false
		},
		completed: {
			labelKey: 'echo.cognition.status_completed',
			shortLabelKey: 'echo.cognition.status_completed_short',
			badgeClass: 'bg-teal-500/15 text-teal-700 dark:text-teal-300 border-teal-500/30',
			dotClass: 'bg-teal-500',
			pulse: false
		},
		idle: {
			labelKey: 'echo.cognition.status_idle',
			shortLabelKey: 'echo.cognition.status_idle',
			badgeClass: 'bg-gray-200/70 dark:bg-gray-800 text-gray-600 dark:text-gray-400 border-gray-300/60 dark:border-gray-700/60',
			dotClass: 'bg-indigo-400',
			pulse: false
		},
		purged: {
			labelKey: 'echo.cognition.status_purged',
			shortLabelKey: 'echo.cognition.status_purged_short',
			badgeClass: 'bg-zinc-500/15 text-zinc-700 dark:text-zinc-300 border-zinc-500/30',
			dotClass: 'bg-zinc-400',
			pulse: false
		}
	};

	const STATUS_PRIORITY: Record<string, number> = {
		running: 9,
		suspended_pare_alert: 8,
		pending_question: 7,
		suspended_checkpoint: 6,
		suspended: 5,
		error: 4,
		killed: 3,
		completed: 2,
		idle: 1,
		purged: 0
	};

	const getStatusBadge = (status?: string | null): StatusUiSpec =>
		STATUS_UI_MAP[status || 'idle'] ?? STATUS_UI_MAP.idle;

	const normalizeGroup = (g: EchoCognitionGroup): Required<Pick<EchoCognitionGroup, 'id' | 'thread_type' | 'icon' | 'color' | 'display_label' | 'member_sids' | 'is_running' | 'updated_at'>> & EchoCognitionGroup => {
		const id = g.id || g.group_id || '';
		const member_sids = g.member_sids ?? g.threads ?? [];
		const model_keys = g.model_keys ?? Array.from(
			new Set(
				member_sids
					.map((sid) => threadMeta[sid]?.model_key)
					.filter((mk): mk is string => Boolean(mk))
			)
		);
		let group_status = g.group_status || '';
		if (!group_status) {
			group_status = member_sids.reduce((best, sid) => {
				const st = threadMeta[sid]?.status || 'idle';
				return (STATUS_PRIORITY[st] ?? 0) > (STATUS_PRIORITY[best] ?? 0) ? st : best;
			}, member_sids.length > 0 ? 'purged' : 'idle');
		}
		const expCandidates = member_sids
			.map((sid) => threadMeta[sid]?.purge_expires_at)
			.filter((v): v is number => typeof v === 'number' && Number.isFinite(v));
		const purge_expires_at =
			group_status === 'purged'
				? (g.purge_expires_at ?? (expCandidates.length > 0 ? Math.min(...expCandidates) : null))
				: null;
		return {
			...g,
			id,
			thread_type: g.thread_type || g.group_type || 'agent',
			icon: g.icon || '🤖',
			color: g.color || 'indigo',
			display_label: g.display_label || g.label || id,
			member_sids,
			model_keys,
			group_status,
			purge_expires_at,
			is_running: Boolean(g.is_running),
			updated_at: Number(g.updated_at ?? 0) || 0
		};
	};

	// Utilise grouped_threads fourni par le backend ou replie sur les threads individuels
	$: groups = ((): ReturnType<typeof normalizeGroup>[] => {
		if (snapshot?.grouped_threads && snapshot.grouped_threads.length > 0) {
			return snapshot.grouped_threads.map(normalizeGroup);
		}
		return sortedSubSids.map((sid) => {
			const meta = threadMeta[sid] ?? {};
			const steps = threads[sid] ?? [];
			const role = meta.display_label || meta.role || steps.find((s) => s.role_id)?.role_id || sid;
			const isRunning = meta.is_running ?? meta.status === 'running';
			const modelKey = meta.model_key;
			return normalizeGroup({
				id: sid,
				thread_type: meta.thread_type || 'agent',
				icon: meta.icon || '🤖',
				color: meta.color || 'indigo',
				display_label: role,
				member_sids: [sid],
				participant_labels: { [sid]: role },
				model_keys: modelKey ? [modelKey] : [],
				is_running: isRunning,
				updated_at: getThreadUpdatedAt(sid),
				steps_count: steps.length,
				merged_steps: steps
			});
		});
	})();

	// Résolution automatique du groupe si echoCognitionSelectedSubSid cible un membre
	$: if (chatId && groups.length > 0) {
		const externalSid = $echoCognitionSelectedSubSid[chatId];
		if (externalSid) {
			const matchingGroup = groups.find(
				(g) => g.id === externalSid || g.member_sids.includes(externalSid)
			);
			if (matchingGroup && matchingGroup.id !== selectedGroupId) {
				selectedGroupId = matchingGroup.id;
				participantFilter = 'all';
				if (
					matchingGroup.member_sids.includes(externalSid) &&
					threadMeta[externalSid]?.is_addressable !== false
				) {
					selectedTargetSids = [externalSid];
				}
			}
		}
		if (!selectedGroupId || !groups.some((g) => g.id === selectedGroupId)) {
			selectedGroupId = groups[0].id;
			participantFilter = 'all';
		}
	}

	$: selectedGroup = groups.find((g) => g.id === selectedGroupId) ?? groups[0] ?? null;

	$: addressableMemberSids = (selectedGroup?.member_sids ?? []).filter(
		(sid) => threadMeta[sid]?.is_addressable !== false && threadMeta[sid]?.status !== 'purged'
	);

	$: if (selectedGroup) {
		const members = selectedGroup.member_sids;
		const validTargets = selectedTargetSids.filter((sid) => addressableMemberSids.includes(sid));
		if (validTargets.length !== selectedTargetSids.length) {
			selectedTargetSids = validTargets;
		}
		if (selectedTargetSids.length === 0 && addressableMemberSids.length > 0) {
			selectedTargetSids =
				participantFilter === 'all'
					? [...addressableMemberSids]
					: addressableMemberSids.includes(participantFilter)
						? [participantFilter]
						: [...addressableMemberSids];
		}
		if (participantFilter !== 'all' && !members.includes(participantFilter)) {
			participantFilter = 'all';
		}
	}

	const selectParticipantFilter = (filter: string) => {
		participantFilter = filter;
		if (filter === 'all') {
			selectedTargetSids = [...addressableMemberSids];
		} else if (addressableMemberSids.includes(filter)) {
			selectedTargetSids = [filter];
		}
	};

	const toggleTargetSid = (sid: string) => {
		explicitlyMentionedSids = [];
		atMenuOpen = false;
		if (!addressableMemberSids.includes(sid)) return;
		if (selectedTargetSids.includes(sid)) {
			if (selectedTargetSids.length > 1) {
				selectedTargetSids = selectedTargetSids.filter((s) => s !== sid);
			}
		} else {
			selectedTargetSids = [...selectedTargetSids, sid];
		}
	};

	const selectAllTargetSids = () => {
		explicitlyMentionedSids = [];
		atMenuOpen = false;
		selectedTargetSids = [...addressableMemberSids];
	};

	const normalizeMentionQuery = (s: string): string =>
		(s ?? '')
			.normalize('NFD')
			.replace(/[\u0300-\u036f]/g, '')
			.toLowerCase();

	$: if ((selectedGroup?.id ?? '') !== lastTrackedGroupId) {
		lastTrackedGroupId = selectedGroup?.id ?? '';
		explicitlyMentionedSids = [];
		atMenuOpen = false;
	}

	$: liveAddressableSids = addressableMemberSids.filter(
		(sid) => threadMeta[sid]?.status !== 'killed' && threadMeta[sid]?.status !== 'purged'
	);

	type AtCandidate =
		| { kind: 'all'; key: string; label: string; subtitle: string }
		| { kind: 'member'; key: string; sid: string; label: string; status: string; engine: string };

	$: atCandidates = ((): AtCandidate[] => {
		const normQ = normalizeMentionQuery(atQuery);
		const allLabel = $i18n.t('echo.cognition.mention_all');
		const list: AtCandidate[] = [];
		if (
			liveAddressableSids.length > 1 &&
			(!normQ ||
				'tous'.startsWith(normQ) ||
				'all'.startsWith(normQ) ||
				normalizeMentionQuery(allLabel).startsWith(normQ))
		) {
			list.push({
				kind: 'all',
				key: '__all__',
				label: allLabel,
				subtitle: $i18n.t('echo.cognition.mention_all_subtitle', {
					count: liveAddressableSids.length
				})
			});
		}
		for (const sid of liveAddressableSids) {
			const label = getParticipantLabel(sid);
			if (
				!normQ ||
				normalizeMentionQuery(label).includes(normQ) ||
				normalizeMentionQuery(sid).includes(normQ)
			) {
				list.push({
					kind: 'member',
					key: sid,
					sid,
					label,
					status: threadMeta[sid]?.status ?? 'idle',
					engine: threadMeta[sid]?.engine ?? 'delegate'
				});
			}
		}
		return list;
	})();

	$: if (atSelectedIdx >= atCandidates.length) {
		atSelectedIdx = Math.max(0, atCandidates.length - 1);
	}

	$: rawGroupSteps = ((): EchoCognitionStep[] => {
		if (!selectedGroup) return [];
		if (selectedGroup.merged_steps && selectedGroup.merged_steps.length > 0) {
			return selectedGroup.merged_steps;
		}
		if (selectedGroup.member_sids.length === 1) {
			return threads[selectedGroup.member_sids[0]] ?? [];
		}
		const merged: EchoCognitionStep[] = [];
		for (const sid of selectedGroup.member_sids) {
			for (const st of threads[sid] ?? []) {
				merged.push(st);
			}
		}
		return merged.sort((a, b) => (Number(a.updated_at ?? 0) - Number(b.updated_at ?? 0)) || (a.step_index - b.step_index));
	})();

	$: displayedSteps =
		participantFilter === 'all'
			? rawGroupSteps
			: rawGroupSteps.filter((s) => s.sub_sid === participantFilter);

	$: selectedQueue = ((): { sid: string; msg: EchoCognitionQueuedMsg }[] => {
		if (!selectedGroup) return [];
		const items: { sid: string; msg: EchoCognitionQueuedMsg }[] = [];
		for (const sid of selectedGroup.member_sids) {
			for (const msg of queuedMap[sid] ?? []) {
				items.push({ sid, msg });
			}
		}
		return items;
	})();

	$: selectedIsRunning = selectedGroup?.is_running ?? false;
	$: targetIsRunning =
		selectedTargetSids.length > 0
			? selectedTargetSids.some((sid) => threadMeta[sid]?.status === 'running')
			: selectedIsRunning;
	$: groupTotalCallsUsed = (selectedGroup?.member_sids ?? []).reduce(
		(acc, sid) => acc + Number(threadMeta[sid]?.total_calls_used ?? 0),
		0
	);
	$: isAllTargetsSelected =
		addressableMemberSids.length > 1 &&
		selectedTargetSids.length === addressableMemberSids.length;
	$: activeThreadSid =
		participantFilter !== 'all'
			? participantFilter
			: selectedGroup?.member_sids.length === 1
				? selectedGroup.member_sids[0]
				: '';
	$: activeThreadMeta = activeThreadSid ? threadMeta[activeThreadSid] : undefined;
	$: activeStatus = activeThreadMeta?.status || selectedGroup?.group_status || (selectedIsRunning ? 'running' : 'idle');
	$: activeStatusBadge = getStatusBadge(activeStatus);
	$: activeSliceUsed = Number(activeThreadMeta?.slice_turns_used ?? activeThreadMeta?.slice_calls_used ?? 0);
	$: activeSliceLimit = Number(activeThreadMeta?.slice_turns_limit ?? activeThreadMeta?.slice_calls_limit ?? 8);
	$: activeSliceTimeout = Number(activeThreadMeta?.slice_timeout_sec ?? 120);
	$: activeTotalUsed = Number(activeThreadMeta?.total_calls_used ?? 0);
	$: activeConsecutiveErrors = Number(activeThreadMeta?.consecutive_errors ?? 0);
	$: activeCheckpointReason = activeThreadMeta?.checkpoint_reason ?? null;
	$: activePurgeExpiresAt =
		activeThreadMeta?.purge_expires_at ?? selectedGroup?.purge_expires_at ?? null;
	$: controlTargetId = activeThreadSid || selectedGroup?.id || '';
	$: canResumeStatus = ['suspended', 'suspended_checkpoint', 'suspended_pare_alert', 'idle', 'pending_question'].includes(activeStatus);

	const formatPurgeDelay = (
		expiresAt?: number | null,
		currentSec: number = nowSec,
		withClock = true,
		translator: i18nType = $i18n
	): string => {
		if (typeof expiresAt !== 'number' || !Number.isFinite(expiresAt) || expiresAt <= 0) {
			return translator.t('echo.cognition.retention_24h');
		}
		const rem = Math.max(0, Math.floor(expiresAt - currentSec));
		if (rem <= 0) return translator.t('echo.cognition.purge_imminent');
		const hours = Math.floor(rem / 3600);
		const mins = Math.floor((rem % 3600) / 60);
		const delayStr = hours > 0 ? `${hours}h ${String(mins).padStart(2, '0')}m` : `${Math.max(1, mins)}m`;
		if (!withClock) return translator.t('echo.cognition.purge_in', { delay: delayStr });
		const hhmm = new Date(expiresAt * 1000).toLocaleTimeString(translator.language || undefined, {
			hour: '2-digit',
			minute: '2-digit'
		});
		return translator.t('echo.cognition.purge_in_at', { delay: delayStr, time: hhmm });
	};

	const getGroupQueueCount = (g: ReturnType<typeof normalizeGroup>): number =>
		g.member_sids.reduce((acc, sid) => acc + (queuedMap[sid]?.length ?? 0), 0);

	const getGroupOptionLabel = (
		g: ReturnType<typeof normalizeGroup>,
		currentSec: number = nowSec,
		translator: i18nType = $i18n
	): string => {
		const statusLabel = translator.t(getStatusBadge(g.group_status).shortLabelKey);
		const queueLen = getGroupQueueCount(g);
		const queueBadge =
			queueLen > 0 ? ` (${translator.t('echo.cognition.queue_badge', { count: queueLen })})` : '';
		const purgeBadge =
			g.group_status === 'purged'
				? ` · ${formatPurgeDelay(g.purge_expires_at, currentSec, false, translator)}`
				: '';
		return `${g.icon} ${g.display_label} — ${statusLabel}${purgeBadge}${queueBadge}`;
	};

	const getParticipantLabel = (sid: string, step?: EchoCognitionStep): string => {
		if (step?.participant_label) return step.participant_label;
		if (selectedGroup?.participant_labels?.[sid]) return selectedGroup.participant_labels[sid];
		const meta = threadMeta[sid];
		return meta?.display_label || meta?.role || step?.role_id || sid;
	};

	const onSelectGroup = (e: Event) => {
		const target = e.currentTarget as HTMLSelectElement;
		if (!chatId || !target.value) return;
		const group = groups.find((g) => g.id === target.value);
		if (!group) return;
		selectedGroupId = group.id;
		participantFilter = 'all';
		selectedTargetSids = group.member_sids.filter(
			(sid) => threadMeta[sid]?.is_addressable !== false
		);
		autoFollow = true;
		manualPause = false;
		pausedNewSteps = 0;
		echoCognitionSelectedSubSid.update((curr) => ({
			...curr,
			[chatId]: group.member_sids[0] ?? group.id
		}));
	};

	const ACCENT_CLASSES: Record<string, string> = {
		cyan: 'border-cyan-500/30 bg-cyan-500/10 text-cyan-700 dark:text-cyan-300',
		purple: 'border-purple-500/30 bg-purple-500/10 text-purple-700 dark:text-purple-300',
		amber: 'border-amber-500/30 bg-amber-500/10 text-amber-700 dark:text-amber-300',
		emerald: 'border-emerald-500/30 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300',
		indigo: 'border-indigo-500/30 bg-indigo-500/10 text-indigo-700 dark:text-indigo-300',
		rose: 'border-rose-500/30 bg-rose-500/10 text-rose-700 dark:text-rose-300',
		sky: 'border-sky-500/30 bg-sky-500/10 text-sky-700 dark:text-sky-300'
	};

	const HEX_COLOR_MAP: Record<string, string> = {
		'#38bdf8': 'cyan',
		'#a855f7': 'purple',
		'#f59e0b': 'amber',
		'#10b981': 'emerald',
		'#6366f1': 'indigo'
	};

	const getAccentClass = (color?: string): string => {
		const key = HEX_COLOR_MAP[(color ?? '').toLowerCase()] ?? color ?? 'indigo';
		return ACCENT_CLASSES[key] ?? ACCENT_CLASSES.indigo;
	};

	interface ParsedStepView {
		thoughtTexts: string[];
		visibleTexts: string[];
		toolCalls: { name: string; args?: any }[];
		toolResponses: { name: string; response?: any }[];
		domMapCounts: number[];
		fallbackRaw: string;
	}

	const extractDomMapGuards = (raw: string): { cleanText: string; domCounts: number[] } => {
		const domCounts: number[] = [];
		let cleanText = raw;

		// 1. Marqueur explicite de Carte DOM injectée par le navigateur
		const domHeaderRegex =
			/Voici les éléments interactifs actuels \(Carte DOM\)\s*:\s*(\[[\s\S]*?\]|\{[\s\S]*?\})/gi;
		cleanText = cleanText.replace(domHeaderRegex, (_match, jsonPart) => {
			try {
				const parsed = JSON.parse(jsonPart);
				const count = Array.isArray(parsed)
					? parsed.length
					: Array.isArray(parsed?.dom_map)
						? parsed.dom_map.length
						: 0;
				domCounts.push(count);
			} catch {
				domCounts.push(0);
			}
			return '';
		});

		// 2. Objet JSON brut contenant "dom_map": [...]
		const rawDomMapRegex = /\{\s*"dom_map"\s*:\s*(\[[\s\S]*?\])[\s\S]*?\}/g;
		cleanText = cleanText.replace(rawDomMapRegex, (_match, arrPart) => {
			try {
				const parsed = JSON.parse(arrPart);
				domCounts.push(Array.isArray(parsed) ? parsed.length : 0);
			} catch {
				domCounts.push(0);
			}
			return '';
		});

		return { cleanText: cleanText.trim(), domCounts };
	};

	const splitImplicitThoughts = (raw: string): { clean: string; thoughts: string[] } => {
		const thoughts: string[] = [];
		let clean = raw;
		clean = clean.replace(/<(?:thought|think)>([\s\S]*?)<\/(?:thought|think)>/gi, (_m, body) => {
			const trimmed = String(body || '').trim();
			if (trimmed) thoughts.push(trimmed);
			return '';
		});
		clean = clean.replace(/<details\b[^>]*type=["']reasoning["'][^>]*>([\s\S]*?)<\/details>/gi, (_m, body) => {
			const stripped = String(body || '').replace(/<summary>[\s\S]*?<\/summary>/gi, '').trim();
			if (stripped) thoughts.push(stripped);
			return '';
		});
		const tpMatch = clean.match(/^\s*Thinking Process\s*:\s*([\s\S]*)$/i);
		if (tpMatch) {
			const splitIdx = clean.search(
				/\n\s*(?:#{1,3}\s+\S|---\s*\n|(?:Final Response|Réponse finale)\s*:?)/i
			);
			if (splitIdx > 0) {
				const thoughtBlock = clean
					.slice(0, splitIdx)
					.replace(/^\s*Thinking Process\s*:\s*/i, '')
					.trim();
				if (thoughtBlock) thoughts.push(thoughtBlock);
				clean = clean.slice(splitIdx).trim();
			} else {
				const body = tpMatch[1].trim();
				if (body) thoughts.push(body);
				clean = '';
			}
		}
		return { clean: clean.trim(), thoughts };
	};

	const pushCleanVisibleText = (result: ParsedStepView, text: string) => {
		const { clean, thoughts } = splitImplicitThoughts(text);
		if (thoughts.length > 0) {
			result.thoughtTexts.push(...thoughts);
		}
		if (!clean) return;
		const { cleanText, domCounts } = extractDomMapGuards(clean);
		if (domCounts.length > 0) {
			result.domMapCounts.push(...domCounts);
		}
		if (cleanText) {
			result.visibleTexts.push(cleanText);
		}
	};

	const parseStepParts = (step: EchoCognitionStep): ParsedStepView => {
		const result: ParsedStepView = {
			thoughtTexts: [],
			visibleTexts: [],
			toolCalls: [],
			toolResponses: [],
			domMapCounts: [],
			fallbackRaw: ''
		};

		const content = step.content;
		if (Array.isArray(content)) {
			for (const part of content) {
				if (!part || typeof part !== 'object') {
					if (typeof part === 'string' && part.trim()) {
						pushCleanVisibleText(result, part);
					}
					continue;
				}
				if (typeof part.text === 'string' && part.text.trim()) {
					if (part.thought) {
						result.thoughtTexts.push(part.text.trim());
					} else {
						pushCleanVisibleText(result, part.text);
					}
				}
				if (part.functionCall && typeof part.functionCall === 'object') {
					result.toolCalls.push({
						name: part.functionCall.name || $i18n.t('echo.cognition.tool_fallback'),
						args: part.functionCall.args
					});
				}
				if (part.functionResponse && typeof part.functionResponse === 'object') {
					result.toolResponses.push({
						name: part.functionResponse.name || $i18n.t('echo.cognition.tool_fallback'),
						response: part.functionResponse.response
					});
				}
			}
		} else if (typeof content === 'string') {
			pushCleanVisibleText(result, content);
		} else if (content && typeof content === 'object') {
			if (Array.isArray((content as any).dom_map)) {
				result.domMapCounts.push((content as any).dom_map.length);
			} else {
				result.fallbackRaw = JSON.stringify(content, null, 2);
			}
		}

		return result;
	};

	const formatTimestamp = (ts: any, lang: string | undefined = $i18n.language): string => {
		if (!ts) return '';
		const d = typeof ts === 'number' ? new Date(ts * 1000) : new Date(ts);
		if (Number.isNaN(d.getTime())) return '';
		return d.toLocaleTimeString(lang || undefined, {
			hour: '2-digit',
			minute: '2-digit',
			second: '2-digit'
		});
	};

	const scrollToBottom = async (smooth = true) => {
		isProgrammaticScroll = true;
		await tick();
		if (feedContainer) {
			feedContainer.scrollTo({
				top: feedContainer.scrollHeight,
				behavior: smooth ? 'smooth' : 'auto'
			});
		}
		setTimeout(() => {
			isProgrammaticScroll = false;
		}, smooth ? 250 : 50);
	};

	const handleFeedScroll = () => {
		if (!feedContainer || isProgrammaticScroll) return;
		const distanceToBottom =
			feedContainer.scrollHeight - feedContainer.scrollTop - feedContainer.clientHeight;
		if (distanceToBottom > 80) {
			if (autoFollow) {
				autoFollow = false;
				pausedAtStepCount = displayedSteps.length;
			}
		} else if (!manualPause && !autoFollow) {
			autoFollow = true;
			pausedNewSteps = 0;
		}
	};

	const pauseAutoFollow = () => {
		manualPause = true;
		autoFollow = false;
		pausedAtStepCount = displayedSteps.length;
		pausedNewSteps = 0;
	};

	const resumeAutoFollow = () => {
		manualPause = false;
		autoFollow = true;
		pausedNewSteps = 0;
		void scrollToBottom(true);
	};

	$: {
		const lastStep = displayedSteps[displayedSteps.length - 1];
		const scrollKey = `${selectedGroupId}:${participantFilter}:${displayedSteps.length}:${isStepPendingTools(lastStep) ? '1' : '0'}:${selectedQueue.length}:${toolCalls.length}`;
		if (activeTab === 'threads' && selectedGroupId && scrollKey !== lastScrolledKey) {
			lastScrolledKey = scrollKey;
			if (autoFollow) {
				void scrollToBottom(true);
			} else {
				pausedNewSteps = Math.max(0, displayedSteps.length - pausedAtStepCount);
			}
		}
	}

	const sendMessage = async () => {
		const text = composerText.trim();
		const targets =
			selectedTargetSids.length > 0
				? selectedTargetSids
				: addressableMemberSids.length > 0
					? [addressableMemberSids[0]]
					: [];
		const primarySid = targets[0] || '';
		if (!text || !chatId || !isSavedChatId(chatId) || !primarySid || sending) return;
		const token = localStorage?.token;
		if (!token) {
			toast.error($i18n.t('echo.cognition.session_expired'));
			return;
		}

		sending = true;
		const previousText = composerText;
		composerText = '';
		try {
			const res = await postEchoSubagentMessage(token, chatId, primarySid, text, targets);
			explicitlyMentionedSids = [];
			atMenuOpen = false;
			const startedCount = res.started_sids?.length ?? (res.status === 'started' ? 1 : 0);
			const queuedCount = res.queued_sids?.length ?? (res.status === 'queued' ? 1 : 0);
			if (targets.length > 1) {
				const parts: string[] = [];
				if (startedCount > 0) {
					parts.push($i18n.t('echo.cognition.broadcast_restarted', { count: startedCount }));
				}
				if (queuedCount > 0) {
					parts.push($i18n.t('echo.cognition.broadcast_queued', { count: queuedCount }));
				}
				const details = parts.join(', ') || $i18n.t('echo.cognition.broadcast_processed');
				toast.info(
					$i18n.t('echo.cognition.broadcast_sent', {
						count: targets.length,
						details
					})
				);
			} else if (res.status === 'queued') {
				const count = res.queue_length ?? 1;
				toast.info($i18n.t('echo.cognition.message_queued', { count }));
			} else {
				toast.success($i18n.t('echo.cognition.message_sent'));
			}
			autoFollow = true;
			manualPause = false;
			pausedNewSteps = 0;
			await refreshCognitionSnapshot(chatId);
			await scrollToBottom(true);
		} catch (e: any) {
			composerText = previousText;
			toast.error(e?.message || $i18n.t('echo.cognition.message_send_error'));
		} finally {
			sending = false;
		}
	};

	const isOrchestratorCall = (call: EchoCognitionToolCall): boolean =>
		call.source === 'orchestrator' || (!call.source && !call.sub_sid);

	$: if (toolsScope === 'group' && !selectedGroup) {
		toolsScope = 'all';
	}

	$: filteredToolCalls = ((): EchoCognitionToolCall[] => {
		if (toolsScope === 'all') return toolCalls;
		if (toolsScope === 'orchestrator') {
			return toolCalls.filter((call) => isOrchestratorCall(call));
		}
		if (toolsScope === 'subagents') {
			return toolCalls.filter((call) => !isOrchestratorCall(call));
		}
		if (toolsScope === 'group' && selectedGroup) {
			return toolCalls.filter((call) => {
				if (isOrchestratorCall(call)) return false;
				if (call.group_id && call.group_id === selectedGroup.id) return true;
				if (call.sub_sid && selectedGroup.member_sids.includes(call.sub_sid)) return true;
				return false;
			});
		}
		return toolCalls;
	})();

	const getMemberRoleIcon = (sid: string): string => {
		const meta = threadMeta[sid];
		if (meta?.member_role === 'strategist') return '🛡️';
		if (meta?.member_role === 'captain') return '⚔️';
		if (meta?.member_role === 'hoplite') return '🔱';
		if (meta?.member_role === 'synthesis' || meta?.engine === 'council_synthesis') return '🏛️';
		return meta?.icon || '';
	};

	const updateAtMenuFromCursor = () => {
		if (!composerTextareaEl || liveAddressableSids.length === 0) {
			atMenuOpen = false;
			return;
		}
		const pos = composerTextareaEl.selectionStart ?? composerText.length;
		const before = composerText.slice(0, pos);
		const match = before.match(/(?:^|\s)@([^\s@]*)$/);
		if (!match) {
			atMenuOpen = false;
			atQuery = '';
			atTriggerStart = -1;
			return;
		}
		const query = match[1] ?? '';
		const triggerStart = before.length - query.length - 1;
		if (!atMenuOpen || triggerStart !== atTriggerStart) {
			atSelectedIdx = 0;
		}
		atQuery = query;
		atTriggerStart = triggerStart;
		atMenuOpen = true;
	};

	const handleTextareaKeyup = (e: KeyboardEvent) => {
		if (['ArrowUp', 'ArrowDown', 'Enter', 'Tab', 'Escape'].includes(e.key)) return;
		updateAtMenuFromCursor();
	};

	const handleTextareaBlur = () => {
		atMenuOpen = false;
	};

	const applyAtCandidate = async (cand: AtCandidate) => {
		const pos = composerTextareaEl?.selectionStart ?? composerText.length;
		const start = atTriggerStart >= 0 ? atTriggerStart : pos;
		const replacement = `@${cand.label} `;
		const before = composerText.slice(0, start);
		const after = composerText.slice(pos);
		composerText = `${before}${replacement}${after}`;
		atMenuOpen = false;
		atQuery = '';
		atTriggerStart = -1;

		if (cand.kind === 'all') {
			explicitlyMentionedSids = [];
			selectAllTargetSids();
		} else {
			if (explicitlyMentionedSids.length === 0) {
				explicitlyMentionedSids = [cand.sid];
				selectedTargetSids = [cand.sid];
			} else {
				if (!explicitlyMentionedSids.includes(cand.sid)) {
					explicitlyMentionedSids = [...explicitlyMentionedSids, cand.sid];
				}
				if (!selectedTargetSids.includes(cand.sid)) {
					selectedTargetSids = [...selectedTargetSids, cand.sid];
				}
			}
		}

		await tick();
		if (composerTextareaEl) {
			const nextCursor = before.length + replacement.length;
			composerTextareaEl.focus();
			composerTextareaEl.setSelectionRange(nextCursor, nextCursor);
		}
	};

	const handleComposerKeydown = (e: KeyboardEvent) => {
		if (atMenuOpen && atCandidates.length > 0) {
			if (e.key === 'ArrowDown') {
				e.preventDefault();
				atSelectedIdx = (atSelectedIdx + 1) % atCandidates.length;
				return;
			}
			if (e.key === 'ArrowUp') {
				e.preventDefault();
				atSelectedIdx = (atSelectedIdx - 1 + atCandidates.length) % atCandidates.length;
				return;
			}
			if (e.key === 'Enter' || e.key === 'Tab') {
				e.preventDefault();
				const chosen = atCandidates[atSelectedIdx] ?? atCandidates[0];
				if (chosen) {
					void applyAtCandidate(chosen);
				}
				return;
			}
			if (e.key === 'Escape') {
				e.preventDefault();
				atMenuOpen = false;
				return;
			}
		}
		if (e.key === 'Enter' && !e.shiftKey) {
			e.preventDefault();
			void sendMessage();
		}
	};

	const CONTROL_TOAST_MAP: Record<EchoSubagentControlAction, string> = {
		suspend: 'echo.cognition.control_suspend_toast',
		resume: 'echo.cognition.control_resume_toast',
		kill: 'echo.cognition.control_kill_toast',
		close: 'echo.cognition.control_close_toast',
		purge_now: 'echo.cognition.control_purge_now_toast'
	};

	const runSubagentControl = async (action: EchoSubagentControlAction) => {
		if (!chatId || !isSavedChatId(chatId) || !controlTargetId || controlActionPending) return;
		const token = localStorage?.token;
		if (!token) {
			toast.error($i18n.t('echo.cognition.session_expired'));
			return;
		}

		controlActionPending = action;
		try {
			await postEchoSubagentControl(token, chatId, controlTargetId, { action });
			toast.success($i18n.t(CONTROL_TOAST_MAP[action]));
			if (action === 'purge_now' && controlTargetId === selectedGroupId) {
				selectedGroupId = '';
			}
			await refreshCognitionSnapshot(chatId);
		} catch (e: any) {
			toast.error(e?.message || $i18n.t('echo.cognition.control_error'));
		} finally {
			controlActionPending = null;
		}
	};
</script>

<div class="flex flex-col h-full bg-white dark:bg-gray-900 text-gray-800 dark:text-gray-100 overflow-hidden">
	<!-- Barre de contrôle supérieure -->
	<div class="flex flex-wrap items-center justify-between gap-2 px-3 py-2 border-b border-gray-200 dark:border-gray-800 bg-gray-50 dark:bg-gray-850 shrink-0">
		<div class="flex flex-wrap items-center gap-2 min-w-0">
			<span class="font-semibold text-sm text-gray-900 dark:text-white flex items-center gap-1.5 whitespace-nowrap shrink-0">
				<svg class="w-4 h-4 text-indigo-500 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
					<circle cx="12" cy="6" r="3" />
					<circle cx="6" cy="18" r="3" />
					<circle cx="18" cy="18" r="3" />
					<path d="M10.5 8.5L7.5 15.5M13.5 8.5l3 7" />
				</svg>
				{$i18n.t('echo.cognition.title')}
			</span>
			<span class="text-[11px] px-2 py-0.5 rounded-full bg-indigo-500/10 text-indigo-600 dark:text-indigo-400 font-mono font-medium shrink-0">
				{$i18n.t('echo.cognition.summary_counts', {
					groups: groups.length,
					tools: toolCalls.length
				})}
			</span>
			{#if activeTab === 'threads' && selectedGroup}
				<div
					role="group"
					aria-label={$i18n.t('echo.cognition.realtime_follow_aria')}
					class="inline-flex items-center rounded-full bg-gray-200/80 dark:bg-gray-800 p-0.5 border border-gray-300/60 dark:border-gray-700/60 shrink-0"
				>
					<button
						type="button"
						on:click={resumeAutoFollow}
						class="inline-flex items-center gap-1 text-[10px] font-semibold px-2 py-0.5 rounded-full transition {autoFollow
							? 'bg-white dark:bg-gray-700 text-red-600 dark:text-red-400 shadow-xs'
							: 'text-gray-600 dark:text-gray-400 hover:text-gray-900 dark:hover:text-gray-200'}"
						title={$i18n.t('echo.cognition.live_enable_title')}
					>
						{$i18n.t('echo.cognition.live_btn')}
					</button>
					<button
						type="button"
						on:click={pauseAutoFollow}
						class="inline-flex items-center gap-1 text-[10px] font-semibold px-2 py-0.5 rounded-full transition {!autoFollow
							? 'bg-white dark:bg-gray-700 text-amber-700 dark:text-amber-300 shadow-xs'
							: 'text-gray-600 dark:text-gray-400 hover:text-gray-900 dark:hover:text-gray-200'}"
						title={$i18n.t('echo.cognition.pause_scroll_title')}
					>
						{$i18n.t('echo.cognition.pause_btn')}
					</button>
				</div>
			{/if}
		</div>

		<div class="flex items-center gap-1 bg-gray-200/80 dark:bg-gray-800 p-0.5 rounded-lg text-xs font-medium shrink-0">
			<button
				type="button"
				class="px-2.5 py-1 rounded-md transition {activeTab === 'threads'
					? 'bg-white dark:bg-gray-700 shadow-sm text-gray-900 dark:text-white'
					: 'text-gray-600 dark:text-gray-400 hover:text-gray-900 dark:hover:text-gray-200'}"
				on:click={() => (activeTab = 'threads')}
			>
				{$i18n.t('echo.cognition.tab_threads')}
			</button>
			<button
				type="button"
				class="px-2.5 py-1 rounded-md transition {activeTab === 'tools'
					? 'bg-white dark:bg-gray-700 shadow-sm text-gray-900 dark:text-white'
					: 'text-gray-600 dark:text-gray-400 hover:text-gray-900 dark:hover:text-gray-200'}"
				on:click={() => (activeTab = 'tools')}
			>
				{$i18n.t('echo.cognition.tab_tools')}
			</button>
			<button
				type="button"
				class="p-1 text-gray-500 hover:text-gray-700 dark:hover:text-gray-300 ml-0.5 disabled:opacity-40"
				title={$i18n.t('echo.cognition.refresh_title')}
				disabled={!isSavedChatId(chatId) || refreshing}
				on:click={handleManualRefresh}
			>
				<svg
					class="w-3.5 h-3.5 {refreshing ? 'animate-spin' : ''}"
					viewBox="0 0 24 24"
					fill="none"
					stroke="currentColor"
					stroke-width="2"
				>
					<path d="M21.5 2v6h-6M21.34 15.57a10 10 0 1 1-.57-8.38l5.67-5.67" />
				</svg>
			</button>
		</div>
	</div>

	{#if initialLoading}
		<div class="flex-1 flex items-center justify-center">
			<EchoSpinner className="w-6 h-6 text-indigo-500" />
		</div>
	{:else if activeTab === 'threads'}
		{#if !isSavedChatId(chatId)}
			<div class="flex-1 flex flex-col items-center justify-center p-6 text-center text-gray-400 text-xs">
				{$i18n.t('echo.cognition.empty_no_chat')}
			</div>
		{:else if groups.length === 0}
			<div class="flex-1 flex flex-col items-center justify-center p-6 text-center text-gray-400 text-xs">
				<svg class="w-8 h-8 mb-2 opacity-50" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5">
					<circle cx="12" cy="12" r="10" />
					<path d="M12 16v-4M12 8h.01" />
				</svg>
				{$i18n.t('echo.cognition.empty_no_subagents')}
			</div>
		{:else}
			<!-- Sélecteur de groupe / sous-agent + méta live -->
			<div class="px-4 py-2.5 border-b border-gray-200 dark:border-gray-800 bg-gray-50/60 dark:bg-gray-850/60 space-y-2 shrink-0">
				<div class="flex items-center gap-2.5">
					<span class="relative flex items-center justify-center w-2.5 h-2.5 shrink-0">
						{#if activeStatusBadge.pulse}
							<span class="absolute inline-flex h-full w-full rounded-full opacity-75 animate-ping {activeStatusBadge.dotClass}"></span>
							<span class="relative inline-flex rounded-full w-2 h-2 {activeStatusBadge.dotClass}"></span>
						{:else}
							<span class="relative inline-flex rounded-full w-2 h-2 {activeStatusBadge.dotClass}"></span>
						{/if}
					</span>

					<select
						aria-label={$i18n.t('echo.cognition.select_group_aria')}
						value={selectedGroupId}
						on:change={onSelectGroup}
						class="flex-1 min-w-0 rounded-lg border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-900 px-2.5 py-1.5 text-xs font-medium text-gray-800 dark:text-gray-100 focus:outline-none focus:ring-2 focus:ring-indigo-500/40"
					>
						{#each groups as g (g.id)}
							<option value={g.id}>{getGroupOptionLabel(g, nowSec, $i18n)}</option>
						{/each}
					</select>

					{#if selectedQueue.length > 0}
						<span class="text-[11px] px-2 py-0.5 rounded-full bg-amber-500/15 text-amber-700 dark:text-amber-300 font-medium shrink-0">
							{$i18n.t('echo.cognition.queue_badge', { count: selectedQueue.length })}
						</span>
					{/if}
				</div>

				{#if selectedGroup}
					<div class="flex flex-wrap items-center justify-between gap-2">
						<div class="flex flex-wrap items-center gap-1.5">
							<span class="inline-flex items-center gap-1 text-[11px] font-medium px-2 py-0.5 rounded-full border {getAccentClass(selectedGroup.color)}">
								<span>{selectedGroup.icon}</span>
								<span class="truncate max-w-[200px]">{selectedGroup.display_label}</span>
							</span>
							<span class="inline-flex items-center gap-1 text-[11px] px-2 py-0.5 rounded-full border font-medium {activeStatusBadge.badgeClass}">
								{activeStatus === 'purged'
									? $i18n.t(activeStatusBadge.shortLabelKey)
									: $i18n.t(activeStatusBadge.labelKey)}
								{#if activeStatus === 'suspended_checkpoint' && activeThreadMeta}
									<span class="font-mono">({activeSliceUsed}/{activeSliceLimit})</span>
								{/if}
							</span>
							{#if activeStatus === 'purged'}
								<span
									class="inline-flex items-center gap-1 text-[10px] font-mono px-2 py-0.5 rounded-full border border-zinc-400/40 bg-zinc-500/10 text-zinc-700 dark:text-zinc-300"
									title={$i18n.t('echo.cognition.purge_deadline_title')}
								>
									⏳ {formatPurgeDelay(activePurgeExpiresAt, nowSec, true, $i18n)}
								</span>
							{/if}
							{#if activeThreadMeta && activeThreadMeta.has_tool_loop !== false}
								<span
									class="inline-flex items-center gap-1 text-[10px] font-mono px-2 py-0.5 rounded-full border border-gray-200 dark:border-gray-700 bg-white/70 dark:bg-gray-900/70 text-gray-600 dark:text-gray-300"
									title={$i18n.t('echo.cognition.slice_turns_title')}
								>
									{$i18n.t('echo.cognition.slice_turns_count', {
										used: activeSliceUsed,
										limit: activeSliceLimit
									})}
									{#if activeTotalUsed > 0}
										<span class="text-gray-400"
											>· {$i18n.t('echo.cognition.total_tools_count', {
												count: activeTotalUsed
											})}</span
										>
									{/if}
								</span>
							{:else if !activeThreadMeta && selectedGroup.member_sids.length > 1}
								<span
									class="inline-flex items-center gap-1 text-[10px] font-mono px-2 py-0.5 rounded-full border border-gray-200 dark:border-gray-700 bg-white/70 dark:bg-gray-900/70 text-gray-600 dark:text-gray-300"
									title={$i18n.t('echo.cognition.group_members_title')}
								>
									{$i18n.t('echo.cognition.group_members_count', {
										count: selectedGroup.member_sids.length
									})}{#if groupTotalCallsUsed > 0} · {$i18n.t(
											'echo.cognition.group_calls_count',
											{ count: groupTotalCallsUsed }
										)}{/if}
								</span>
							{/if}
							{#if activeConsecutiveErrors > 0}
								<span class="inline-flex items-center gap-1 text-[10px] font-mono px-2 py-0.5 rounded-full border border-red-500/30 bg-red-500/10 text-red-600 dark:text-red-400">
									{$i18n.t('echo.cognition.consecutive_errors', {
										count: activeConsecutiveErrors
									})}
								</span>
							{/if}
							{#each selectedGroup.model_keys ?? [] as mk}
								{@const badge = getEchoModelBadge(mk)}
								{#if badge}
									<span class="inline-flex items-center gap-1 text-[10px] font-medium px-2 py-0.5 rounded-full border {badge.badgeClass}">
										<span>{badge.icon}</span>
										<span>{$i18n.t(badge.labelKey)}</span>
									</span>
								{/if}
							{/each}
						</div>

						<!-- Barre de pilotage temps réel -->
						<div class="flex items-center gap-1 shrink-0">
							{#if activeStatus === 'running'}
								<button
									type="button"
									disabled={Boolean(controlActionPending)}
									on:click={() => runSubagentControl('suspend')}
									class="inline-flex items-center gap-1 px-2 py-0.5 rounded-lg text-[11px] font-medium border border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-300 hover:bg-amber-500/20 transition disabled:opacity-40"
									title={$i18n.t('echo.cognition.suspend_title')}
								>
									{$i18n.t('echo.cognition.pause_btn')}
								</button>
								<button
									type="button"
									disabled={Boolean(controlActionPending)}
									on:click={() => runSubagentControl('kill')}
									class="inline-flex items-center gap-1 px-2 py-0.5 rounded-lg text-[11px] font-medium border border-rose-500/40 bg-rose-500/10 text-rose-700 dark:text-rose-300 hover:bg-rose-500/20 transition disabled:opacity-40"
									title={$i18n.t('echo.cognition.kill_title')}
								>
									{$i18n.t('echo.cognition.stop_btn')}
								</button>
							{:else if activeStatus === 'purged'}
								<button
									type="button"
									disabled={Boolean(controlActionPending)}
									on:click={() => runSubagentControl('purge_now')}
									class="inline-flex items-center gap-1 px-2 py-0.5 rounded-lg text-[11px] font-medium border border-rose-500/40 bg-rose-500/10 text-rose-700 dark:text-rose-300 hover:bg-rose-500/20 transition disabled:opacity-40"
									title={$i18n.t('echo.cognition.purge_now_title')}
								>
									{$i18n.t('echo.cognition.purge_now_btn')}
								</button>
							{:else}
								{#if canResumeStatus}
									<button
										type="button"
										disabled={Boolean(controlActionPending)}
										on:click={() => runSubagentControl('resume')}
										class="inline-flex items-center gap-1 px-2 py-0.5 rounded-lg text-[11px] font-medium border border-emerald-500/40 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300 hover:bg-emerald-500/20 transition disabled:opacity-40"
										title={$i18n.t('echo.cognition.resume_title', {
											limit: activeSliceLimit
										})}
									>
										{$i18n.t('echo.cognition.resume_btn', { limit: activeSliceLimit })}
									</button>
								{/if}
								<button
									type="button"
									disabled={Boolean(controlActionPending)}
									on:click={() => runSubagentControl('close')}
									class="inline-flex items-center gap-1 px-2 py-0.5 rounded-lg text-[11px] font-medium border border-gray-300 dark:border-gray-700 bg-white dark:bg-gray-900 text-gray-600 dark:text-gray-300 hover:border-rose-400 hover:text-rose-600 dark:hover:text-rose-400 transition disabled:opacity-40"
									title={$i18n.t('echo.cognition.close_title')}
								>
									{$i18n.t('echo.cognition.close_btn')}
								</button>
							{/if}
						</div>
					</div>

					{#if activeStatus === 'suspended_checkpoint'}
						<div class="rounded-lg px-2.5 py-1.5 text-[11px] bg-amber-500/10 border border-amber-500/30 text-amber-800 dark:text-amber-300">
							{$i18n.t('echo.cognition.checkpoint_banner_prefix', {
								reason:
									activeCheckpointReason === 'timeout'
										? $i18n.t('echo.cognition.checkpoint_reason_timeout', {
												sec: activeSliceTimeout
											})
										: $i18n.t('echo.cognition.checkpoint_reason_turns', {
												used: activeSliceUsed,
												limit: activeSliceLimit
											})
							})}
							<strong>{$i18n.t('echo.cognition.checkpoint_resume_label', { limit: activeSliceLimit })}</strong>
							{$i18n.t('echo.cognition.checkpoint_banner_suffix')}
						</div>
					{:else if activeStatus === 'suspended_pare_alert'}
						<div class="rounded-lg px-2.5 py-1.5 text-[11px] bg-red-500/10 border border-red-500/30 text-red-700 dark:text-red-300">
							{$i18n.t('echo.cognition.pare_alert_banner')}
						</div>
					{:else if activeStatus === 'pending_question'}
						<div class="rounded-lg px-2.5 py-1.5 text-[11px] bg-amber-500/10 border border-amber-500/30 text-amber-800 dark:text-amber-300">
							{$i18n.t('echo.cognition.pending_question_banner')}
						</div>
					{:else if activeStatus === 'purged'}
						<div class="rounded-lg px-2.5 py-1.5 text-[11px] bg-zinc-500/10 border border-zinc-500/30 text-zinc-700 dark:text-zinc-300">
							{$i18n.t('echo.cognition.purged_banner', {
								delay: formatPurgeDelay(activePurgeExpiresAt, nowSec, true, $i18n)
							})}
						</div>
					{/if}

					<!-- Filtre par participant pour les groupes multi-agents -->
					{#if selectedGroup.member_sids.length > 1}
						<div class="flex flex-wrap items-center gap-1 pt-0.5">
							<button
								type="button"
								on:click={() => selectParticipantFilter('all')}
								class="text-[11px] px-2 py-0.5 rounded-full border transition {participantFilter === 'all'
									? 'bg-indigo-600 text-white border-indigo-600'
									: 'bg-white dark:bg-gray-900 text-gray-600 dark:text-gray-300 border-gray-200 dark:border-gray-700 hover:border-indigo-400'}"
							>
								{$i18n.t('echo.cognition.filter_all', { count: rawGroupSteps.length })}
							</button>
							{#each selectedGroup.member_sids as sid (sid)}
								{@const memberStatus = threadMeta[sid]?.status || 'idle'}
								{@const memberBadge = getStatusBadge(memberStatus)}
								{@const roleIcon = getMemberRoleIcon(sid)}
								<button
									type="button"
									on:click={() => selectParticipantFilter(sid)}
									class="inline-flex items-center gap-1 text-[11px] px-2 py-0.5 rounded-full border transition truncate max-w-[210px] {participantFilter === sid
										? 'bg-indigo-600 text-white border-indigo-600'
										: 'bg-white dark:bg-gray-900 text-gray-600 dark:text-gray-300 border-gray-200 dark:border-gray-700 hover:border-indigo-400'}"
								>
									{#if memberStatus === 'completed'}
										<span class="text-[10px] text-teal-500 {participantFilter === sid ? 'text-teal-200' : ''} shrink-0">✓</span>
									{:else if memberStatus === 'error' || memberStatus === 'killed'}
										<span class="text-[10px] text-red-500 {participantFilter === sid ? 'text-red-200' : ''} shrink-0">✕</span>
									{:else if memberStatus === 'purged'}
										<span class="text-[10px] text-zinc-400 shrink-0">🗄️</span>
									{:else}
										<span class="w-1.5 h-1.5 rounded-full shrink-0 {memberBadge.dotClass} {memberBadge.pulse ? 'animate-pulse' : ''}"></span>
									{/if}
									{#if roleIcon}
										<span class="shrink-0">{roleIcon}</span>
									{/if}
									<span class="truncate">{(threadMeta[sid]?.depth ?? 1) > 1 ? '↳ ' : ''}{getParticipantLabel(sid)}</span>
								</button>
							{/each}
						</div>
					{/if}
				{/if}
			</div>

			<!-- Fil des échanges -->
			<div class="relative flex-1 min-h-0 flex flex-col">
				<div
					bind:this={feedContainer}
					on:scroll={handleFeedScroll}
					class="flex-1 overflow-y-auto p-4 space-y-3"
				>
					{#if displayedSteps.length === 0}
						<div class="flex items-center justify-center h-32 text-xs text-gray-400">
							{$i18n.t('echo.cognition.starting_subagent')}
						</div>
					{:else}
						{#each displayedSteps as step (`${step.sub_sid}:${step.step_index}`)}
							{@const parsed = parseStepParts(step)}
							{@const stepModelBadge = getEchoModelBadge(step.model_key || threadMeta[step.sub_sid]?.model_key)}
							{@const escalationBadge = getEchoModelBadge(step.escalation_target)}
							{@const isMultiMember = (selectedGroup?.member_sids.length ?? 0) > 1}
							{#if step.role === 'user'}
								{#if step.origin === 'tool' && !step.clean_text && parsed.toolResponses.length > 0 && parsed.domMapCounts.length === 0}
									<!-- Retours d'outils discrets -->
									<div class="flex flex-wrap items-center gap-1.5 px-1">
										{#each parsed.toolResponses as tr}
											<span class="inline-flex items-center gap-1 text-[11px] px-2 py-0.5 rounded-full bg-gray-100 dark:bg-gray-800 text-gray-500 dark:text-gray-400 border border-gray-200/70 dark:border-gray-700/70">
												<span class="w-1.5 h-1.5 rounded-full bg-emerald-500"></span>
												{$i18n.t('echo.cognition.tool_return', { name: tr.name })}
											</span>
										{/each}
									</div>
								{:else if step.origin === 'human'}
									<!-- Message humain -->
									<div class="rounded-xl p-3 bg-emerald-50/70 dark:bg-emerald-950/25 border border-emerald-200/80 dark:border-emerald-800/40 space-y-1.5">
										<div class="flex items-center justify-between gap-2">
											<div class="flex items-center gap-1.5">
												<span class="text-[11px] font-semibold px-2 py-0.5 rounded-full bg-emerald-500/15 text-emerald-700 dark:text-emerald-300">
													{$i18n.t('echo.cognition.sender_you')}
												</span>
												{#if isMultiMember}
													<span class="text-[10px] px-1.5 py-0.5 rounded-full bg-gray-200/70 dark:bg-gray-800 text-gray-600 dark:text-gray-300">
														→ {getParticipantLabel(step.sub_sid, step)}
													</span>
												{/if}
											</div>
											<span class="text-[11px] text-gray-400 font-mono">
												{formatTimestamp(step.updated_at, $i18n.language)}
											</span>
										</div>
										<div class="text-xs text-gray-800 dark:text-gray-100 whitespace-pre-wrap leading-relaxed">
											{step.clean_text ?? parsed.visibleTexts.join('\n')}
										</div>
									</div>
								{:else if step.origin === 'peer'}
									<!-- Message Pair -->
									<div class="rounded-xl p-3 bg-amber-50/70 dark:bg-amber-950/25 border border-amber-200/80 dark:border-amber-800/40 space-y-1.5">
										<div class="flex items-center justify-between gap-2">
											<div class="flex items-center gap-1.5">
												<span class="text-[11px] font-semibold px-2 py-0.5 rounded-full bg-amber-500/15 text-amber-700 dark:text-amber-300">
													{$i18n.t('echo.cognition.sender_peer')}
												</span>
												{#if isMultiMember}
													<span class="text-[10px] px-1.5 py-0.5 rounded-full bg-amber-500/10 text-amber-700 dark:text-amber-300">
														→ {getParticipantLabel(step.sub_sid, step)}
													</span>
												{/if}
											</div>
											<span class="text-[11px] text-gray-400 font-mono">
												{formatTimestamp(step.updated_at, $i18n.language)}
											</span>
										</div>
										<div class="text-xs text-gray-800 dark:text-gray-100 whitespace-pre-wrap leading-relaxed">
											{step.clean_text ?? parsed.visibleTexts.join('\n')}
										</div>
									</div>
								{:else if step.origin === 'handoff'}
									<!-- Contrat de Relais -->
									<div class="rounded-xl p-3 bg-purple-50/70 dark:bg-purple-950/25 border border-purple-200/80 dark:border-purple-800/40 space-y-1.5">
										<div class="flex items-center justify-between gap-2">
											<div class="flex items-center gap-1.5">
												<span class="text-[11px] font-semibold px-2 py-0.5 rounded-full bg-purple-500/15 text-purple-700 dark:text-purple-300">
													{$i18n.t('echo.cognition.sender_handoff')}
												</span>
												{#if isMultiMember}
													<span class="text-[10px] px-1.5 py-0.5 rounded-full bg-purple-500/10 text-purple-700 dark:text-purple-300">
														→ {getParticipantLabel(step.sub_sid, step)}
													</span>
												{/if}
											</div>
											<span class="text-[11px] text-gray-400 font-mono">
												{formatTimestamp(step.updated_at, $i18n.language)}
											</span>
										</div>
										<div class="text-xs text-gray-800 dark:text-gray-100 whitespace-pre-wrap leading-relaxed">
											{step.clean_text ?? parsed.visibleTexts.join('\n')}
										</div>
									</div>
								{:else}
									<!-- Directive orchestrateur -->
									<div class="rounded-xl p-3 bg-indigo-50/70 dark:bg-indigo-950/25 border border-indigo-200/80 dark:border-indigo-800/40 space-y-1.5">
										<div class="flex items-center justify-between gap-2">
											<div class="flex items-center gap-1.5">
												<span class="text-[11px] font-semibold px-2 py-0.5 rounded-full bg-indigo-500/15 text-indigo-700 dark:text-indigo-300">
													{$i18n.t('echo.cognition.sender_orchestrator')}
												</span>
												{#if isMultiMember}
													<span class="text-[10px] px-1.5 py-0.5 rounded-full bg-indigo-500/10 text-indigo-600 dark:text-indigo-300">
														→ {getParticipantLabel(step.sub_sid, step)}
													</span>
												{/if}
											</div>
											<span class="text-[11px] text-gray-400 font-mono">
												{formatTimestamp(step.updated_at, $i18n.language)}
											</span>
										</div>
										{#if step.clean_text || parsed.visibleTexts.length > 0}
											<div class="text-xs text-gray-800 dark:text-gray-100 whitespace-pre-wrap leading-relaxed">
												{step.clean_text ?? parsed.visibleTexts.join('\n')}
											</div>
										{/if}
										{#if parsed.domMapCounts.length > 0}
											<div class="flex flex-wrap gap-1.5">
												{#each parsed.domMapCounts as domCount}
													<span class="inline-flex items-center gap-1 text-[10px] px-2 py-0.5 rounded-full bg-cyan-500/10 text-cyan-700 dark:text-cyan-300 border border-cyan-500/20 font-mono">
														{$i18n.t('echo.cognition.dom_map_badge', { count: domCount })}
													</span>
												{/each}
											</div>
										{/if}
										{#if parsed.toolResponses.length > 0}
											<div class="flex flex-wrap gap-1.5 pt-1">
												{#each parsed.toolResponses as tr}
													<span class="inline-flex items-center gap-1 text-[11px] px-2 py-0.5 rounded-full bg-white/80 dark:bg-gray-900/70 text-gray-600 dark:text-gray-300 border border-gray-200 dark:border-gray-700">
														{$i18n.t('echo.cognition.tool_return', { name: tr.name })}
													</span>
												{/each}
											</div>
										{/if}
									</div>
								{/if}
							{:else}
								<!-- Réponse du sous-agent (model) -->
								<div
									class="rounded-xl p-3 space-y-2 border {step.is_question
										? 'bg-amber-50/60 dark:bg-amber-950/20 border-amber-300 dark:border-amber-700/60'
										: 'bg-gray-50 dark:bg-gray-850 border-gray-200 dark:border-gray-800'}"
								>
									<div class="flex items-center justify-between gap-2 flex-wrap">
										<div class="flex items-center gap-1.5 flex-wrap">
											<span class="text-[11px] font-semibold px-2 py-0.5 rounded-full bg-gray-200 dark:bg-gray-700 text-gray-700 dark:text-gray-200">
												{getParticipantLabel(step.sub_sid, step)}
											</span>
											{#if stepModelBadge}
												<span class="inline-flex items-center gap-1 text-[10px] font-medium px-2 py-0.5 rounded-full border {stepModelBadge.badgeClass}">
													<span>{stepModelBadge.icon}</span>
													<span>{$i18n.t(stepModelBadge.labelKey)}</span>
												</span>
											{/if}
											{#if step.is_question}
												<span class="inline-flex items-center gap-1 text-[10px] font-semibold px-2 py-0.5 rounded-full bg-amber-500/20 text-amber-800 dark:text-amber-300 border border-amber-500/30">
													{$i18n.t('echo.cognition.question_badge')}
												</span>
											{/if}
										</div>
										<span class="text-[11px] text-gray-400 font-mono">
											{formatTimestamp(step.updated_at, $i18n.language)}
										</span>
									</div>

									{#if step.escalation_target}
										<div class="flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg bg-purple-500/10 border border-purple-500/25 text-[11px] text-purple-700 dark:text-purple-300 font-medium">
											<span>{$i18n.t('echo.cognition.cognitive_transition')}</span>
											{#if escalationBadge}
												<span class="inline-flex items-center gap-1 text-[10px] font-semibold px-2 py-0.5 rounded-full border {escalationBadge.badgeClass}">
													<span>{escalationBadge.icon}</span>
													<span>{$i18n.t(escalationBadge.labelKey)}</span>
												</span>
											{:else}
												<span class="font-mono">{step.escalation_target}</span>
											{/if}
										</div>
									{/if}

									{#if parsed.thoughtTexts.length > 0}
										<details class="rounded-lg bg-white/70 dark:bg-gray-900/60 border border-gray-200/70 dark:border-gray-800 text-[11px]">
											<summary class="cursor-pointer select-none px-2.5 py-1.5 text-gray-500 dark:text-gray-400 font-medium hover:text-gray-700 dark:hover:text-gray-200">
												{$i18n.t('echo.cognition.internal_reflection')}
											</summary>
											<div class="px-2.5 pb-2 pt-1 text-gray-600 dark:text-gray-300 whitespace-pre-wrap leading-relaxed border-t border-gray-100 dark:border-gray-800">
												{parsed.thoughtTexts.join('\n\n')}
											</div>
										</details>
									{/if}

									{#if parsed.visibleTexts.length > 0}
										<div class="text-xs text-gray-800 dark:text-gray-100 whitespace-pre-wrap leading-relaxed">
											{parsed.visibleTexts.join('\n')}
										</div>
									{:else if parsed.fallbackRaw}
										<pre class="font-mono text-[11px] overflow-x-auto p-2 bg-white dark:bg-gray-900 rounded border border-gray-200 dark:border-gray-800">{parsed.fallbackRaw}</pre>
									{/if}

									{#if parsed.domMapCounts.length > 0}
										<div class="flex flex-wrap gap-1.5">
											{#each parsed.domMapCounts as domCount}
												<span class="inline-flex items-center gap-1 text-[10px] px-2 py-0.5 rounded-full bg-cyan-500/10 text-cyan-700 dark:text-cyan-300 border border-cyan-500/20 font-mono">
													{$i18n.t('echo.cognition.dom_map_badge', { count: domCount })}
												</span>
											{/each}
										</div>
									{/if}

									{#if parsed.toolCalls.length > 0}
										{@const pendingTools = isStepPendingTools(step)}
										<div class="flex flex-wrap items-center gap-1.5 pt-0.5">
											{#each parsed.toolCalls as tc}
												<span class="inline-flex items-center gap-1 text-[11px] px-2 py-0.5 rounded-full bg-purple-500/10 text-purple-700 dark:text-purple-300 border border-purple-500/20 font-mono">
													<span class="w-1.5 h-1.5 rounded-full bg-purple-500 {pendingTools ? 'animate-ping' : ''}"></span>
													{tc.name}
												</span>
											{/each}
											{#if pendingTools}
												<span class="inline-flex items-center gap-1 text-[11px] px-2 py-0.5 rounded-full bg-amber-500/15 text-amber-700 dark:text-amber-300 border border-amber-500/30 animate-pulse font-medium">
													{$i18n.t('echo.cognition.executing_tools')}
												</span>
											{/if}
										</div>
									{/if}
								</div>
							{/if}
						{/each}
					{/if}
				</div>

				{#if !autoFollow}
					<div class="pointer-events-none absolute bottom-3 left-0 right-0 flex justify-center">
						<button
							type="button"
							on:click={resumeAutoFollow}
							class="pointer-events-auto inline-flex items-center gap-1.5 px-3 py-1.5 rounded-full text-xs font-semibold bg-gray-900/90 dark:bg-gray-100/95 text-white dark:text-gray-900 shadow-lg hover:scale-[1.02] transition"
						>
							<span>{$i18n.t('echo.cognition.resume_live_follow')}</span>
							{#if pausedNewSteps > 0}
								<span class="px-1.5 py-0.5 rounded-full text-[10px] font-mono bg-red-500 text-white">
									+{pausedNewSteps}
								</span>
							{/if}
						</button>
					</div>
				{/if}
			</div>

			<!-- Bandeau file d'attente FIFO -->
			{#if selectedQueue.length > 0}
				<div class="mx-3 mb-2 rounded-xl border border-amber-300/80 dark:border-amber-700/60 bg-amber-50 dark:bg-amber-950/30 px-3 py-2 space-y-1.5 shrink-0">
					<div class="flex items-center justify-between text-[11px] font-semibold text-amber-800 dark:text-amber-300">
						<span>{$i18n.t('echo.cognition.queue_banner', { count: selectedQueue.length })}</span>
					</div>
					<div class="space-y-1 max-h-24 overflow-y-auto">
						{#each selectedQueue as item, idx (item.msg.id ?? `${item.sid}:${idx}`)}
							<div class="text-xs text-amber-900 dark:text-amber-100 bg-white/70 dark:bg-gray-900/50 rounded-lg px-2 py-1 border border-amber-200/70 dark:border-amber-800/40 whitespace-pre-wrap">
								{#if (selectedGroup?.member_sids.length ?? 0) > 1}
									<span class="font-semibold text-[10px] mr-1">[{getParticipantLabel(item.sid)}]</span>
								{/if}
								{item.msg.content}
							</div>
						{/each}
					</div>
				</div>
			{/if}

			<!-- Compositeur interactif -->
			{#if activeStatus === 'purged' || addressableMemberSids.length === 0}
				<div class="px-3 py-2 border-t border-gray-200 dark:border-gray-800 bg-gray-50/70 dark:bg-gray-850/70 text-[11px] text-gray-500 dark:text-gray-400 shrink-0">
					{#if activeStatus === 'purged'}
						{$i18n.t('echo.cognition.readonly_purged', {
							delay: formatPurgeDelay(activePurgeExpiresAt, nowSec, true, $i18n)
						})}
					{:else}
						{$i18n.t('echo.cognition.readonly_thread')}
					{/if}
				</div>
			{:else}
				<div class="p-3 border-t border-gray-200 dark:border-gray-800 bg-gray-50/70 dark:bg-gray-850/70 shrink-0 space-y-2">
					{#if activeThreadMeta && activeThreadMeta.is_addressable === false}
						<div class="text-[10px] text-amber-700 dark:text-amber-300 bg-amber-500/10 border border-amber-500/20 rounded-lg px-2 py-1">
							{$i18n.t('echo.cognition.non_interactive_step', {
								label: getParticipantLabel(activeThreadSid)
							})}
						</div>
					{/if}
					{#if addressableMemberSids.length > 1}
						<div class="flex flex-wrap items-center gap-1.5 text-[11px]">
							<span class="text-gray-500 dark:text-gray-400 shrink-0">{$i18n.t('echo.cognition.recipients_label')}</span>
							<button
								type="button"
								on:click={selectAllTargetSids}
								class="inline-flex items-center gap-1 px-2 py-0.5 rounded-full border text-[11px] font-medium transition {isAllTargetsSelected
									? 'bg-indigo-600 text-white border-indigo-600'
									: 'bg-white dark:bg-gray-900 text-gray-600 dark:text-gray-300 border-gray-200 dark:border-gray-700 hover:border-indigo-400'}"
							>
								{$i18n.t('echo.cognition.recipients_all', {
									count: addressableMemberSids.length
								})}
							</button>
							{#each addressableMemberSids as sid (sid)}
								{@const isSelected = selectedTargetSids.includes(sid)}
								<button
									type="button"
									on:click={() => toggleTargetSid(sid)}
									class="inline-flex items-center gap-1 px-2 py-0.5 rounded-full border text-[11px] transition truncate max-w-[180px] {isSelected
										? 'bg-indigo-500/15 text-indigo-700 dark:text-indigo-300 border-indigo-500/40 font-medium'
										: 'bg-white dark:bg-gray-900 text-gray-500 dark:text-gray-400 border-gray-200 dark:border-gray-700 hover:border-indigo-400'}"
								>
									<span>{isSelected ? '✓' : '+'}</span>
									<span class="truncate">{(threadMeta[sid]?.depth ?? 1) > 1 ? '↳ ' : ''}{getParticipantLabel(sid)}</span>
								</button>
							{/each}
						</div>
					{/if}

					<div class="relative flex items-end gap-2">
						{#if atMenuOpen && atCandidates.length > 0}
							<div
								class="absolute bottom-full left-0 mb-1.5 z-30 w-72 max-w-[calc(100%-3rem)] max-h-52 overflow-y-auto rounded-xl border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-900 shadow-lg p-1 text-xs"
							>
								{#each atCandidates as cand, idx (cand.key)}
									<button
										type="button"
										on:mousedown|preventDefault={() => void applyAtCandidate(cand)}
										on:mousemove={() => (atSelectedIdx = idx)}
										class="w-full flex items-center justify-between gap-2 px-2.5 py-1.5 rounded-lg text-left transition {idx ===
										atSelectedIdx
											? 'bg-indigo-500/15 text-indigo-700 dark:text-indigo-300'
											: 'text-gray-700 dark:text-gray-200 hover:bg-gray-100 dark:hover:bg-gray-800'}"
									>
										<span class="font-medium truncate">@{cand.label}</span>
										<span class="text-[10px] text-gray-400 dark:text-gray-500 shrink-0 truncate max-w-[140px]">
											{#if cand.kind === 'all'}
												{cand.subtitle}
											{:else}
												{cand.engine} · {cand.status}
											{/if}
										</span>
									</button>
								{/each}
							</div>
						{/if}
						<textarea
							bind:this={composerTextareaEl}
							bind:value={composerText}
							on:input={updateAtMenuFromCursor}
							on:click={updateAtMenuFromCursor}
							on:keyup={handleTextareaKeyup}
							on:blur={handleTextareaBlur}
							on:keydown={handleComposerKeydown}
							rows="2"
							disabled={sending}
							placeholder={(isAllTargetsSelected
								? $i18n.t('echo.cognition.placeholder_broadcast', {
										count: selectedTargetSids.length
									})
								: targetIsRunning
									? $i18n.t('echo.cognition.placeholder_queued')
									: $i18n.t('echo.cognition.placeholder_direct')) +
								(liveAddressableSids.length > 1
									? $i18n.t('echo.cognition.placeholder_mention_hint')
									: '')}
							class="flex-1 resize-none rounded-xl border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-900 px-3 py-2 text-xs text-gray-800 dark:text-gray-100 placeholder-gray-400 focus:outline-none focus:ring-2 focus:ring-indigo-500/40 disabled:opacity-50"
						></textarea>
						<button
							type="button"
							disabled={sending || !composerText.trim() || selectedTargetSids.length === 0}
							on:click={sendMessage}
							class="px-3 py-2 rounded-xl text-xs font-medium bg-indigo-600 hover:bg-indigo-700 text-white transition disabled:opacity-40 disabled:cursor-not-allowed shrink-0 flex items-center gap-1.5"
						>
							{#if sending}
								<EchoSpinner className="w-3.5 h-3.5" />
							{:else}
								<svg class="w-3.5 h-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
									<path d="M22 2L11 13M22 2l-7 20-4-9-9-4 20-7z" />
								</svg>
							{/if}
							{#if isAllTargetsSelected}
								{$i18n.t('echo.cognition.send_all', { count: selectedTargetSids.length })}
							{:else if selectedTargetSids.length > 1}
								{$i18n.t('echo.cognition.send_count', { count: selectedTargetSids.length })}
							{:else}
								{$i18n.t('echo.cognition.send')}
							{/if}
						</button>
					</div>
					<div class="text-[10px] text-gray-400">
						{$i18n.t('echo.cognition.composer_hint')}
					</div>
				</div>
			{/if}
		{/if}
	{:else}
		<!-- Onglet Appels d'outils -->
		<div class="flex-1 overflow-y-auto p-4 space-y-3">
			{#if toolCalls.length > 0}
				<div class="flex flex-wrap items-center justify-between gap-2">
					<span class="text-[11px] text-gray-500 dark:text-gray-400">
						{$i18n.t('echo.cognition.tools_displayed_count', {
							count: filteredToolCalls.length
						})}
					</span>
					<div class="inline-flex flex-wrap items-center rounded-lg bg-gray-100 dark:bg-gray-800 p-0.5 text-[11px] border border-gray-200 dark:border-gray-700">
						<button
							type="button"
							on:click={() => (toolsScope = 'all')}
							class="px-2 py-0.5 rounded-md transition {toolsScope === 'all'
								? 'bg-white dark:bg-gray-700 text-gray-900 dark:text-white shadow-xs font-medium'
								: 'text-gray-500 dark:text-gray-400'}"
						>
							{$i18n.t('echo.cognition.tools_scope_all')}
						</button>
						<button
							type="button"
							on:click={() => (toolsScope = 'orchestrator')}
							class="px-2 py-0.5 rounded-md transition {toolsScope === 'orchestrator'
								? 'bg-white dark:bg-gray-700 text-gray-900 dark:text-white shadow-xs font-medium'
								: 'text-gray-500 dark:text-gray-400'}"
						>
							{$i18n.t('echo.cognition.tools_scope_orchestrator')}
						</button>
						<button
							type="button"
							on:click={() => (toolsScope = 'subagents')}
							class="px-2 py-0.5 rounded-md transition {toolsScope === 'subagents'
								? 'bg-white dark:bg-gray-700 text-gray-900 dark:text-white shadow-xs font-medium'
								: 'text-gray-500 dark:text-gray-400'}"
						>
							{$i18n.t('echo.cognition.tools_scope_subagents')}
						</button>
						{#if selectedGroup}
							<button
								type="button"
								on:click={() => (toolsScope = 'group')}
								title={selectedGroup.display_label}
								class="px-2 py-0.5 rounded-md transition {toolsScope === 'group'
									? 'bg-white dark:bg-gray-700 text-gray-900 dark:text-white shadow-xs font-medium'
									: 'text-gray-500 dark:text-gray-400'}"
							>
								{$i18n.t('echo.cognition.tools_scope_group')}
							</button>
						{/if}
					</div>
				</div>
			{/if}
			{#if filteredToolCalls.length === 0}
				<div class="flex flex-col items-center justify-center h-48 text-gray-400 text-xs">
					<svg class="w-8 h-8 mb-2 opacity-50" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5">
						<path d="M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.77-3.77a6 6 0 0 1-7.94 7.94l-6.91 6.91a2.12 2.12 0 0 1-3-3l6.91-6.91a6 6 0 0 1 7.94-7.94l-3.76 3.76z" />
					</svg>
					{$i18n.t('echo.cognition.tools_empty')}
				</div>
			{:else}
				<div class="space-y-2">
					{#each filteredToolCalls as call (call.entry_id ?? `${call.call_id ?? ''}:${call.timestamp ?? 0}:${call.function_name}`)}
						{@const rawArgs = call.args ?? call.args_json}
						{@const isOrch = isOrchestratorCall(call)}
						{@const originIcon = isOrch ? '🧠' : (call.actor_icon || '🤖')}
						{@const originLabel = isOrch ? $i18n.t('echo.cognition.sender_orchestrator') : (call.actor_label || call.sub_sid || '')}
						{@const originColor = isOrch ? 'indigo' : (call.actor_color || 'emerald')}
						{@const showGroupSuffix = !isOrch && Boolean(call.group_label) && call.group_label !== originLabel}
						<div class="p-3 rounded-xl border border-gray-200 dark:border-gray-800 bg-white dark:bg-gray-850 font-mono text-xs space-y-1.5">
							<div class="flex items-center justify-between gap-2">
								<div class="flex items-center gap-2 min-w-0">
									<span class="w-1.5 h-1.5 rounded-full bg-emerald-500 shrink-0"></span>
									<span class="font-bold text-emerald-600 dark:text-emerald-400 truncate">
										{call.function_name}
									</span>
									{#if originLabel}
										<span
											class="inline-flex items-center gap-1 font-sans text-[10px] font-medium px-1.5 py-0.5 rounded-md border shrink-0 max-w-[220px] truncate {getAccentClass(originColor)}"
											title={showGroupSuffix ? `${originLabel} · ${call.group_label}` : originLabel}
										>
											<span class="shrink-0">{originIcon}</span>
											<span class="truncate">{originLabel}{#if showGroupSuffix} · {call.group_label}{/if}</span>
										</span>
									{/if}
								</div>
								<span class="text-[11px] text-gray-400 shrink-0">{formatTimestamp(call.timestamp, $i18n.language)}</span>
							</div>

							{#if call.call_id}
								<div class="text-[10px] text-gray-400 truncate">
									{$i18n.t('echo.cognition.tool_ref', { id: call.call_id })}
								</div>
							{/if}

							{#if rawArgs !== undefined && rawArgs !== null}
								<div class="p-2 bg-gray-50 dark:bg-gray-900 rounded-lg border border-gray-100 dark:border-gray-800 overflow-x-auto text-[11px]">
									<pre>{typeof rawArgs === 'object' ? JSON.stringify(rawArgs, null, 2) : rawArgs}</pre>
								</div>
							{/if}
						</div>
					{/each}
				</div>
			{/if}
		</div>
	{/if}
</div>
