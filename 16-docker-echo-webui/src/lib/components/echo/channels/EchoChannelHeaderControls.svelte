<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 -->
<script lang="ts">
	import { goto } from '$app/navigation';
	import { onDestroy, onMount } from 'svelte';
	import { toast } from 'svelte-sonner';
	import ProfileImage from '$lib/components/chat/Messages/ProfileImage.svelte';
	import Spinner from '$lib/components/common/Spinner.svelte';
	import Tooltip from '$lib/components/common/Tooltip.svelte';
	import { getEchoToken } from '$lib/apis/echo';
	import {
		deleteEchoChannel,
		inviteEchoChannelMembers,
		leaveEchoChannel,
		listEchoInvitableUsers,
		removeEchoChannelMember,
		updateEchoChannelSettings,
		type EchoChannelInvitableUser,
		type EchoChannelSettingsUpdate
	} from '$lib/apis/echo/channels';
	import { user } from '$lib/stores';
	import {
		ECHO_COGNITIVE_MODELS,
		computeClampedPopoverStyle,
		echoActiveChannelStates,
		echoPartnerWhispers,
		getEchoModelBadge,
		refreshEchoChannelState,
		refreshEchoChannels
	} from '$lib/stores/echo';

	export let chatId: string = '';

	const MAX_MEMBERS = 8;
	const MIN_TOKENS = 2048;
	const MAX_TOKENS = 65535;
	const THINKING_OPTIONS: Array<{ value: 'minimal' | 'low' | 'medium' | 'high'; label: string }> = [
		{ value: 'minimal', label: 'Minimal' },
		{ value: 'low', label: 'Low' },
		{ value: 'medium', label: 'Medium' },
		{ value: 'high', label: 'High' }
	];

	let mounted = false;
	let loadedChatId = '';

	let showEcho0Popover = false;
	let echo0PopoverStyle = '';
	let echo0AnchorRef: HTMLDivElement | null = null;

	let showPartnerPopover = false;
	let partnerPopoverStyle = '';
	let partnerAnchorRef: HTMLDivElement | null = null;

	let savingEcho0 = false;
	let savingPartner = false;

	let echo0MaxTokensDraft = 16384;
	let partnerMaxTokensDraft = 16384;
	let lastEcho0TokensSynced: number | null = null;
	let lastPartnerTokensSynced: number | null = null;

	let showInvitePicker = false;
	let loadingInvitable = false;
	let invitableUsers: EchoChannelInvitableUser[] = [];
	let inviteSelectedIds: string[] = [];
	let sendingInvites = false;

	let removingUid = '';
	let confirmDeleteChannel = false;
	let deletingChannel = false;
	let confirmLeaveChannel = false;
	let leavingChannel = false;

	const extractModelKey = (policy?: string | null): string => {
		const raw = (policy || '').trim();
		if (!raw) return 'MODEL_ATHENA';
		if (raw.includes(':')) {
			return raw.split(':').pop() || 'MODEL_ATHENA';
		}
		return raw;
	};

	const clampTokens = (val: number): number => {
		const num = Number.isFinite(val) ? Math.round(val) : 16384;
		return Math.min(MAX_TOKENS, Math.max(MIN_TOKENS, num));
	};

	const ensureStateLoaded = async (cid: string) => {
		const clean = (cid || '').trim();
		if (!clean) return;
		await refreshEchoChannelState(clean);
	};

	$: normalizedChatId = (chatId || '').trim();
	$: if (mounted && normalizedChatId && normalizedChatId !== loadedChatId) {
		loadedChatId = normalizedChatId;
		showEcho0Popover = false;
		showPartnerPopover = false;
		showInvitePicker = false;
		confirmDeleteChannel = false;
		confirmLeaveChannel = false;
		void ensureStateLoaded(normalizedChatId);
	}

	$: channelState = normalizedChatId ? ($echoActiveChannelStates[normalizedChatId] ?? null) : null;
	$: if (
		mounted &&
		normalizedChatId &&
		channelState &&
		channelState.my_member === null &&
		loadedChatId === normalizedChatId
	) {
		// Sécurité : si seul un broadcast WS sans my_member est en cache, hydrater my_member
		void ensureStateLoaded(normalizedChatId);
	}

	$: members = channelState?.members ?? [];
	$: activeOrPendingMembers = members.filter((m) => m.status === 'joined' || m.status === 'pending');
	$: joinedMembers = members.filter((m) => m.status === 'joined');
	$: echo0Config = channelState?.echo0_config ?? {
		echo0_mode: 'mention',
		echo0_policy: 'AUTO:MODEL_ATHENA',
		echo0_thinking: 'medium',
		echo0_max_tokens: 16384
	};
	$: myMember = channelState?.my_member ?? null;
	$: isMaster = Boolean(channelState && $user?.id && channelState.master_uid === $user.id);
	$: echo0ModelKey = extractModelKey(echo0Config.echo0_policy);
	$: echo0Badge = getEchoModelBadge(echo0ModelKey);
	$: partnerModelKey = extractModelKey(myMember?.cognitive_policy || 'AUTO:MODEL_APOLLO');
	$: partnerBadge = getEchoModelBadge(partnerModelKey);
	$: cognitiveModelsList = Object.values(ECHO_COGNITIVE_MODELS);

	$: if (
		echo0Config?.echo0_max_tokens &&
		echo0Config.echo0_max_tokens !== lastEcho0TokensSynced
	) {
		lastEcho0TokensSynced = echo0Config.echo0_max_tokens;
		echo0MaxTokensDraft = echo0Config.echo0_max_tokens;
	}

	$: if (
		myMember?.max_output_tokens &&
		myMember.max_output_tokens !== lastPartnerTokensSynced
	) {
		lastPartnerTokensSynced = myMember.max_output_tokens;
		partnerMaxTokensDraft = myMember.max_output_tokens;
	}

	const updatePopoverPositions = () => {
		if (showEcho0Popover && echo0AnchorRef) {
			echo0PopoverStyle = computeClampedPopoverStyle(echo0AnchorRef, 368);
		}
		if (showPartnerPopover && partnerAnchorRef) {
			partnerPopoverStyle = computeClampedPopoverStyle(partnerAnchorRef, 320);
		}
	};

	const toggleEcho0Popover = () => {
		showEcho0Popover = !showEcho0Popover;
		if (showEcho0Popover) {
			showPartnerPopover = false;
			confirmDeleteChannel = false;
			confirmLeaveChannel = false;
			echo0PopoverStyle = computeClampedPopoverStyle(echo0AnchorRef, 368);
		}
	};

	const togglePartnerPopover = () => {
		showPartnerPopover = !showPartnerPopover;
		if (showPartnerPopover) {
			showEcho0Popover = false;
			partnerPopoverStyle = computeClampedPopoverStyle(partnerAnchorRef, 320);
		}
	};

	const handleWindowClick = (e: MouseEvent) => {
		const target = e.target as Node | null;
		if (!target) return;
		if (showEcho0Popover && echo0AnchorRef && !echo0AnchorRef.contains(target)) {
			showEcho0Popover = false;
		}
		if (showPartnerPopover && partnerAnchorRef && !partnerAnchorRef.contains(target)) {
			showPartnerPopover = false;
		}
	};

	const handleWindowKeyDown = (e: KeyboardEvent) => {
		if (e.key === 'Escape') {
			showEcho0Popover = false;
			showPartnerPopover = false;
		}
	};

	const applySettingsUpdate = async (
		updates: EchoChannelSettingsUpdate,
		target: 'echo0' | 'partner'
	) => {
		if (!normalizedChatId) return;
		const token = getEchoToken();
		if (!token) return;
		if (target === 'echo0') savingEcho0 = true;
		else savingPartner = true;
		try {
			const updated = await updateEchoChannelSettings(token, normalizedChatId, updates);
			echoActiveChannelStates.update((all) => ({ ...all, [normalizedChatId]: updated }));
		} catch (err: any) {
			toast.error(err?.message || 'Impossible de mettre à jour les réglages.');
		} finally {
			if (target === 'echo0') savingEcho0 = false;
			else savingPartner = false;
		}
	};

	const openInvitePicker = async () => {
		showInvitePicker = !showInvitePicker;
		if (!showInvitePicker) return;
		inviteSelectedIds = [];
		const token = getEchoToken();
		if (!token) return;
		loadingInvitable = true;
		try {
			const allUsers = await listEchoInvitableUsers(token);
			const existingUids = new Set(activeOrPendingMembers.map((m) => m.user_id));
			invitableUsers = allUsers.filter((u) => !existingUids.has(u.id));
		} catch (err: any) {
			invitableUsers = [];
			toast.error(err?.message || 'Erreur lors du chargement des utilisateurs.');
		} finally {
			loadingInvitable = false;
		}
	};

	const toggleInviteCandidate = (uid: string) => {
		if (inviteSelectedIds.includes(uid)) {
			inviteSelectedIds = inviteSelectedIds.filter((id) => id !== uid);
			return;
		}
		const remainingSlots = Math.max(0, MAX_MEMBERS - activeOrPendingMembers.length);
		if (inviteSelectedIds.length >= remainingSlots) {
			toast.warning(`Capacité maximale du canal (${MAX_MEMBERS} membres) atteinte.`);
			return;
		}
		inviteSelectedIds = [...inviteSelectedIds, uid];
	};

	const handleSendInvites = async () => {
		if (!normalizedChatId || inviteSelectedIds.length === 0) return;
		const token = getEchoToken();
		if (!token) return;
		sendingInvites = true;
		try {
			const updated = await inviteEchoChannelMembers(token, normalizedChatId, inviteSelectedIds);
			echoActiveChannelStates.update((all) => ({ ...all, [normalizedChatId]: updated }));
			inviteSelectedIds = [];
			showInvitePicker = false;
			toast.success('Invitations envoyées.');
		} catch (err: any) {
			toast.error(err?.message || "Échec de l'envoi des invitations.");
		} finally {
			sendingInvites = false;
		}
	};

	const handleRemoveMember = async (targetUid: string) => {
		if (!normalizedChatId || !targetUid) return;
		const token = getEchoToken();
		if (!token) return;
		removingUid = targetUid;
		try {
			await removeEchoChannelMember(token, normalizedChatId, targetUid);
			await refreshEchoChannelState(normalizedChatId, token);
			toast.success('Participant retiré du canal.');
		} catch (err: any) {
			toast.error(err?.message || 'Impossible de retirer ce participant.');
		} finally {
			removingUid = '';
		}
	};

	const handleLeaveChannel = async () => {
		if (!normalizedChatId) return;
		const token = getEchoToken();
		if (!token) return;
		leavingChannel = true;
		try {
			await leaveEchoChannel(token, normalizedChatId);
			echoActiveChannelStates.update((all) => {
				const next = { ...all };
				delete next[normalizedChatId];
				return next;
			});
			echoPartnerWhispers.update((all) => {
				const next = { ...all };
				delete next[normalizedChatId];
				return next;
			});
			await refreshEchoChannels(token);
			showEcho0Popover = false;
			toast.success('Vous avez quitté le canal.');
			await goto('/');
		} catch (err: any) {
			toast.error(err?.message || 'Impossible de quitter le canal.');
		} finally {
			leavingChannel = false;
			confirmLeaveChannel = false;
		}
	};

	const handleDeleteChannel = async () => {
		if (!normalizedChatId) return;
		const token = getEchoToken();
		if (!token) return;
		deletingChannel = true;
		try {
			await deleteEchoChannel(token, normalizedChatId);
			echoActiveChannelStates.update((all) => {
				const next = { ...all };
				delete next[normalizedChatId];
				return next;
			});
			echoPartnerWhispers.update((all) => {
				const next = { ...all };
				delete next[normalizedChatId];
				return next;
			});
			await refreshEchoChannels(token);
			showEcho0Popover = false;
			toast.success('Canal supprimé.');
			await goto('/');
		} catch (err: any) {
			toast.error(err?.message || 'Impossible de supprimer le canal.');
		} finally {
			deletingChannel = false;
			confirmDeleteChannel = false;
		}
	};

	onMount(() => {
		mounted = true;
		window.addEventListener('click', handleWindowClick);
		window.addEventListener('keydown', handleWindowKeyDown);
		window.addEventListener('resize', updatePopoverPositions);
		window.visualViewport?.addEventListener('resize', updatePopoverPositions);
		window.visualViewport?.addEventListener('scroll', updatePopoverPositions);
		if (normalizedChatId) {
			loadedChatId = normalizedChatId;
			void ensureStateLoaded(normalizedChatId);
		}
	});

	onDestroy(() => {
		if (typeof window !== 'undefined') {
			window.removeEventListener('click', handleWindowClick);
			window.removeEventListener('keydown', handleWindowKeyDown);
			window.removeEventListener('resize', updatePopoverPositions);
			window.visualViewport?.removeEventListener('resize', updatePopoverPositions);
			window.visualViewport?.removeEventListener('scroll', updatePopoverPositions);
		}
	});
</script>

<div class="flex items-center gap-1.5 min-w-0">
	<!-- 1. Participants du salon (avatars, couronne Maître, badges temps réel ✨ Écho #k) -->
	{#if activeOrPendingMembers.length > 0}
		<div
			class="hidden md:flex items-center gap-1 h-[1.875rem] px-2 rounded-xl border border-gray-200/80 dark:border-gray-700/80 bg-gray-100/70 dark:bg-gray-800/70 overflow-hidden max-w-[26rem]"
		>
			{#each activeOrPendingMembers as member (member.user_id)}
				<Tooltip
					content={`${member.name}${member.role === 'master' ? ' (Maître)' : ''}${
						member.status === 'pending' ? ' · En attente' : ''
					}${member.is_echo_active && member.echo_number ? ` · ✨ Écho #${member.echo_number} en veille` : ''}`}
					className="inline-flex shrink-0"
				>
					<div
						class="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-lg text-[11px] {member.status ===
						'pending'
							? 'opacity-55 border border-dashed border-gray-300 dark:border-gray-600'
							: 'bg-white/80 dark:bg-gray-900/70 border border-gray-200/70 dark:border-gray-700/70'}"
					>
						<ProfileImage
							src={member.profile_image_url || undefined}
							className="size-4 !rounded-full shrink-0"
						/>
						{#if member.role === 'master'}
							<span class="text-[10px] leading-none" aria-label="Maître">👑</span>
						{/if}
						<span class="max-w-[5.5rem] truncate font-medium text-gray-800 dark:text-gray-200">
							{member.name}
						</span>
						{#if member.status === 'joined' && member.is_echo_active && member.echo_number}
							<span
								class="inline-flex items-center gap-0.5 px-1 py-0.2 rounded-md text-[10px] font-semibold bg-amber-500/15 text-amber-700 dark:text-amber-300 border border-amber-500/30"
							>
								✨ Écho #{member.echo_number}
							</span>
						{/if}
					</div>
				</Tooltip>
			{/each}
		</div>
	{/if}

	<!-- 2. Contrôle & Popover Écho #0 -->
	<div class="relative flex items-center" bind:this={echo0AnchorRef}>
		<button
			type="button"
			class="h-[1.875rem] max-md:h-9 inline-flex items-center gap-1.5 px-2.5 max-md:px-2 text-xs font-medium rounded-xl border border-gray-200/80 dark:border-gray-700/80 bg-gray-100/80 dark:bg-gray-800/80 hover:bg-gray-200/70 dark:hover:bg-gray-700/80 text-gray-800 dark:text-gray-200 transition shadow-xs select-none"
			on:click|stopPropagation={toggleEcho0Popover}
			title={`Écho #0 — ${echo0Config.echo0_mode === 'autonomous' ? 'Autonome' : '@ Appel'} · Réglages & participants du canal`}
			aria-label={`Écho #0 — ${echo0Config.echo0_mode === 'autonomous' ? 'Autonome' : '@ Appel'}`}
		>
			<span class="font-semibold"><span class="hidden md:inline">Écho </span>#0</span>
			<span
				class="px-1.5 py-0.2 rounded-md text-[10px] font-semibold {echo0Config.echo0_mode ===
				'autonomous'
					? 'bg-emerald-500/15 text-emerald-700 dark:text-emerald-300'
					: 'bg-indigo-500/15 text-indigo-700 dark:text-indigo-300'}"
			>
				{#if echo0Config.echo0_mode === 'autonomous'}
					<span>👂</span><span class="hidden md:inline"> Autonome</span>
				{:else}
					<span>@</span><span class="hidden md:inline"> Appel</span>
				{/if}
			</span>
			{#if echo0Badge}
				<span class="hidden md:inline-flex items-center gap-0.5 text-[10px] opacity-90">
					<span>{echo0Badge.icon}</span>
					<span>{echo0Badge.label}</span>
				</span>
			{/if}
		</button>

		{#if showEcho0Popover}
			<div
				style={echo0PopoverStyle}
				class="top-full mt-2 absolute max-h-[min(78dvh,34rem)] overflow-y-auto p-3.5 rounded-xl shadow-xl bg-white dark:bg-gray-900 border border-gray-200 dark:border-gray-800 text-xs z-50"
				role="dialog"
				aria-label="Configuration Écho #0 et membres"
			>
				<div class="flex items-center justify-between pb-2 mb-2.5 border-b border-gray-100 dark:border-gray-800">
					<div class="flex items-center gap-1.5">
						<span class="font-semibold text-gray-900 dark:text-white">Écho #0 — IA du Canal</span>
						{#if savingEcho0}
							<Spinner className="size-3.5" />
						{/if}
					</div>
					<span class="text-[10px] px-1.5 py-0.5 rounded bg-gray-100 dark:bg-gray-800 text-gray-500">
						{isMaster ? 'Maître' : 'Lecture seule'}
					</span>
				</div>

				<!-- Posture Écho #0 -->
				<div class="space-y-3">
					<div>
						<div class="text-[11px] font-medium text-gray-500 dark:text-gray-400 mb-1">Posture</div>
						{#if isMaster}
							<div class="grid grid-cols-2 gap-1.5">
								<button
									type="button"
									class="px-2 py-1.5 max-md:py-2 max-md:min-h-9 rounded-lg border text-left transition {echo0Config.echo0_mode ===
									'mention'
										? 'border-indigo-500 bg-indigo-500/10 text-indigo-700 dark:text-indigo-200 font-semibold'
										: 'border-gray-200 dark:border-gray-800 hover:bg-gray-50 dark:hover:bg-gray-800'}"
									disabled={savingEcho0}
									on:click={() => applySettingsUpdate({ echo0_mode: 'mention' }, 'echo0')}
								>
									@ Sur appel
								</button>
								<button
									type="button"
									class="px-2 py-1.5 max-md:py-2 max-md:min-h-9 rounded-lg border text-left transition {echo0Config.echo0_mode ===
									'autonomous'
										? 'border-emerald-500 bg-emerald-500/10 text-emerald-700 dark:text-emerald-200 font-semibold'
										: 'border-gray-200 dark:border-gray-800 hover:bg-gray-50 dark:hover:bg-gray-800'}"
									disabled={savingEcho0}
									on:click={() => applySettingsUpdate({ echo0_mode: 'autonomous' }, 'echo0')}
								>
									👂 Autonome
								</button>
							</div>
						{:else}
							<div class="px-2.5 py-1.5 rounded-lg bg-gray-50 dark:bg-gray-850 text-gray-700 dark:text-gray-300">
								{echo0Config.echo0_mode === 'autonomous' ? '👂 Autonome (sentinelle active)' : '@ Sur appel uniquement'}
							</div>
						{/if}
					</div>

					<!-- Modèle cognitif -->
					<div>
						<div class="text-[11px] font-medium text-gray-500 dark:text-gray-400 mb-1">Niveau cognitif</div>
						{#if isMaster}
							<div class="grid grid-cols-2 gap-1.5">
								{#each cognitiveModelsList as m (m.key)}
									{@const active = echo0ModelKey === m.key}
									<button
										type="button"
										class="px-2 py-1 max-md:py-2 max-md:min-h-9 rounded-lg border text-left flex items-center gap-1.5 transition {active
											? 'border-indigo-500 bg-indigo-500/10 font-semibold text-gray-900 dark:text-white'
											: 'border-gray-200 dark:border-gray-800 text-gray-600 dark:text-gray-300 hover:bg-gray-50 dark:hover:bg-gray-800'}"
										disabled={savingEcho0}
										on:click={() =>
											applySettingsUpdate({ echo0_policy: `AUTO:${m.key}` }, 'echo0')}
									>
										<span>{m.icon}</span>
										<span>{m.label}</span>
									</button>
								{/each}
							</div>
						{:else}
							<div class="px-2.5 py-1.5 rounded-lg bg-gray-50 dark:bg-gray-850 text-gray-700 dark:text-gray-300">
								{echo0Badge ? `${echo0Badge.icon} ${echo0Badge.label}` : echo0ModelKey}
							</div>
						{/if}
					</div>

					<!-- Réflexion & Max Tokens -->
					<div class="grid grid-cols-2 gap-2">
						<div>
							<label
								for="echo0-thinking-select"
								class="block text-[11px] font-medium text-gray-500 dark:text-gray-400 mb-1"
							>
								Réflexion
							</label>
							{#if isMaster}
								<select
									id="echo0-thinking-select"
									class="w-full px-2 py-1.5 max-md:py-2 max-md:min-h-9 max-md:text-base rounded-lg border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-850 text-gray-800 dark:text-gray-200"
									value={echo0Config.echo0_thinking || 'medium'}
									disabled={savingEcho0}
									on:change={(e) =>
										applySettingsUpdate(
											{ echo0_thinking: e.currentTarget.value },
											'echo0'
										)}
								>
									{#each THINKING_OPTIONS as opt (opt.value)}
										<option value={opt.value}>{opt.label}</option>
									{/each}
								</select>
							{:else}
								<div class="px-2 py-1.5 rounded-lg bg-gray-50 dark:bg-gray-850 capitalize">
									{echo0Config.echo0_thinking || 'medium'}
								</div>
							{/if}
						</div>

						<div>
							<label
								for="echo0-max-tokens-input"
								class="block text-[11px] font-medium text-gray-500 dark:text-gray-400 mb-1"
							>
								Max Tokens
							</label>
							{#if isMaster}
								<div class="flex items-center gap-1">
									<input
										id="echo0-max-tokens-input"
										type="number"
										min={MIN_TOKENS}
										max={MAX_TOKENS}
										step="1024"
										bind:value={echo0MaxTokensDraft}
										class="w-full px-2 py-1.5 max-md:py-2 max-md:min-h-9 max-md:text-base rounded-lg border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-850 text-gray-800 dark:text-gray-200 font-mono"
										disabled={savingEcho0}
										on:keydown={(e) => {
											if (e.key === 'Enter') {
												const val = clampTokens(echo0MaxTokensDraft);
												echo0MaxTokensDraft = val;
												void applySettingsUpdate({ echo0_max_tokens: val }, 'echo0');
											}
										}}
									/>
									<button
										type="button"
										class="px-2 py-1.5 max-md:py-2 max-md:min-h-9 rounded-lg bg-gray-100 dark:bg-gray-800 hover:bg-gray-200 dark:hover:bg-gray-700 text-[11px] font-medium"
										disabled={savingEcho0}
										on:click={() => {
											const val = clampTokens(echo0MaxTokensDraft);
											echo0MaxTokensDraft = val;
											void applySettingsUpdate({ echo0_max_tokens: val }, 'echo0');
										}}
									>
										OK
									</button>
								</div>
							{:else}
								<div class="px-2 py-1.5 rounded-lg bg-gray-50 dark:bg-gray-850 font-mono">
									{echo0Config.echo0_max_tokens || 16384}
								</div>
							{/if}
						</div>
					</div>

					<!-- Participants & Invitations -->
					<div class="pt-2 border-t border-gray-100 dark:border-gray-800">
						<div class="flex items-center justify-between mb-1.5">
							<span class="text-[11px] font-semibold text-gray-700 dark:text-gray-300">
								Participants ({joinedMembers.length}/{MAX_MEMBERS})
							</span>
							{#if isMaster && activeOrPendingMembers.length < MAX_MEMBERS}
								<button
									type="button"
									class="px-2 py-0.5 max-md:py-2 max-md:min-h-9 rounded-md bg-indigo-500/10 text-indigo-600 dark:text-indigo-300 hover:bg-indigo-500/20 font-medium transition"
									on:click={openInvitePicker}
								>
									{showInvitePicker ? 'Fermer' : '+ Inviter'}
								</button>
							{/if}
						</div>

						{#if isMaster && showInvitePicker}
							<div class="mb-2.5 p-2 rounded-lg border border-indigo-500/30 bg-indigo-500/5 space-y-2">
								{#if loadingInvitable}
									<div class="flex items-center gap-1.5 text-[11px] text-gray-500 py-1">
										<Spinner className="size-3.5" />
										<span>Chargement...</span>
									</div>
								{:else if invitableUsers.length === 0}
									<div class="text-[11px] text-gray-400">Aucun utilisateur à inviter.</div>
								{:else}
									<div class="max-h-28 overflow-y-auto space-y-1">
										{#each invitableUsers as cand (cand.id)}
											{@const picked = inviteSelectedIds.includes(cand.id)}
											<button
												type="button"
												class="w-full flex items-center justify-between px-2 py-1 max-md:py-2 max-md:min-h-9 rounded text-left {picked
													? 'bg-indigo-500/20 text-indigo-800 dark:text-indigo-200'
													: 'hover:bg-gray-100 dark:hover:bg-gray-800'}"
												on:click={() => toggleInviteCandidate(cand.id)}
											>
												<span class="truncate">{cand.name}</span>
												<span class="text-[10px]">{picked ? '✓' : '+'}</span>
											</button>
										{/each}
									</div>
									<button
										type="button"
										class="w-full py-1 max-md:py-2 max-md:min-h-9 rounded-md bg-indigo-600 hover:bg-indigo-500 text-white font-semibold disabled:opacity-50"
										disabled={sendingInvites || inviteSelectedIds.length === 0}
										on:click={handleSendInvites}
									>
										{sendingInvites
											? 'Envoi...'
											: `Envoyer (${inviteSelectedIds.length})`}
									</button>
								{/if}
							</div>
						{/if}

						<div class="space-y-1 max-h-36 overflow-y-auto">
							{#each activeOrPendingMembers as member (member.user_id)}
								<div class="flex items-center justify-between gap-2 px-2 py-1 rounded-lg bg-gray-50/80 dark:bg-gray-850/80">
									<div class="flex items-center gap-1.5 min-w-0">
										<ProfileImage
											src={member.profile_image_url || undefined}
											className="size-4 !rounded-full shrink-0"
										/>
										<span class="truncate font-medium text-gray-800 dark:text-gray-200">
											{member.role === 'master' ? '👑 ' : ''}{member.name}
										</span>
										{#if member.status === 'pending'}
											<span class="text-[10px] text-amber-500">(en attente)</span>
										{:else if member.is_echo_active && member.echo_number}
											<span class="text-[10px] text-amber-500">✨ #{member.echo_number}</span>
										{/if}
									</div>
									{#if isMaster && member.role !== 'master'}
										<button
											type="button"
											class="text-[10px] px-1.5 py-0.5 max-md:py-2 max-md:min-h-9 rounded text-red-600 dark:text-red-400 hover:bg-red-500/10 transition shrink-0"
											disabled={removingUid === member.user_id}
											on:click={() => handleRemoveMember(member.user_id)}
										>
											{removingUid === member.user_id ? '...' : 'Retirer'}
										</button>
									{/if}
								</div>
							{/each}
						</div>
					</div>

					<!-- Actions destructives Maître / Invité -->
					<div class="pt-2 border-t border-gray-100 dark:border-gray-800 flex items-center justify-end gap-2">
						{#if isMaster}
							{#if !confirmDeleteChannel}
								<button
									type="button"
									class="px-2.5 py-1 max-md:py-2 max-md:min-h-9 rounded-lg text-[11px] font-medium text-red-600 dark:text-red-400 hover:bg-red-500/10 transition"
									on:click={() => (confirmDeleteChannel = true)}
								>
									Supprimer le canal
								</button>
							{:else}
								<span class="text-[11px] text-red-600 dark:text-red-400 mr-auto">Confirmation ?</span>
								<button
									type="button"
									class="px-2 py-1 max-md:py-2 max-md:min-h-9 rounded-lg text-[11px] bg-gray-100 dark:bg-gray-800"
									disabled={deletingChannel}
									on:click={() => (confirmDeleteChannel = false)}
								>
									Annuler
								</button>
								<button
									type="button"
									class="px-2.5 py-1 max-md:py-2 max-md:min-h-9 rounded-lg text-[11px] font-semibold bg-red-600 hover:bg-red-500 text-white"
									disabled={deletingChannel}
									on:click={handleDeleteChannel}
								>
									{deletingChannel ? 'Suppression...' : 'Confirmer'}
								</button>
							{/if}
						{:else if myMember?.status === 'joined'}
							{#if !confirmLeaveChannel}
								<button
									type="button"
									class="px-2.5 py-1 max-md:py-2 max-md:min-h-9 rounded-lg text-[11px] font-medium text-red-600 dark:text-red-400 hover:bg-red-500/10 transition"
									on:click={() => (confirmLeaveChannel = true)}
								>
									Quitter le canal
								</button>
							{:else}
								<span class="text-[11px] text-red-600 dark:text-red-400 mr-auto">Quitter ?</span>
								<button
									type="button"
									class="px-2 py-1 max-md:py-2 max-md:min-h-9 rounded-lg text-[11px] bg-gray-100 dark:bg-gray-800"
									disabled={leavingChannel}
									on:click={() => (confirmLeaveChannel = false)}
								>
									Annuler
								</button>
								<button
									type="button"
									class="px-2.5 py-1 max-md:py-2 max-md:min-h-9 rounded-lg text-[11px] font-semibold bg-red-600 hover:bg-red-500 text-white"
									disabled={leavingChannel}
									on:click={handleLeaveChannel}
								>
									{leavingChannel ? 'Départ...' : 'Confirmer'}
								</button>
							{/if}
						{/if}
					</div>
				</div>
			</div>
		{/if}
	</div>

	<!-- 3. Bouton & Popover personnel Mon Écho #k -->
	{#if myMember && myMember.status === 'joined'}
		{@const partnerNum = myMember.echo_number || 1}
		<div class="relative flex items-center" bind:this={partnerAnchorRef}>
			<div
				class="h-[1.875rem] max-md:h-9 inline-flex items-center rounded-xl border overflow-hidden shadow-xs select-none {myMember.is_echo_active
					? 'border-amber-500/40 bg-amber-500/10 text-amber-800 dark:text-amber-200'
					: 'border-gray-200/80 dark:border-gray-700/80 bg-gray-100/80 dark:bg-gray-800/80 text-gray-700 dark:text-gray-300'}"
			>
				<button
					type="button"
					class="h-full px-2 max-md:px-2.5 text-xs font-medium inline-flex items-center gap-1 hover:bg-black/5 dark:hover:bg-white/5 transition"
					disabled={savingPartner}
					on:click|stopPropagation={() =>
						applySettingsUpdate({ is_echo_active: !myMember?.is_echo_active }, 'partner')}
					title={myMember.is_echo_active
						? `Mon Écho #${partnerNum} est en veille : il peut vous proposer spontanément une intervention. Cliquer pour passer en mode « Sur demande » (dialogue privé et « Réponds pour moi » restent disponibles).`
						: `Mon Écho #${partnerNum} est sur demande : il ne propose rien spontanément. Cliquer pour le mettre en veille.`}
					aria-label={myMember.is_echo_active
						? `Mon Écho #${partnerNum} — Veille (cliquer pour passer sur demande)`
						: `Mon Écho #${partnerNum} — Sur demande (cliquer pour mettre en veille)`}
				>
					<span>{myMember.is_echo_active ? '👂' : '⚪'}</span>
					<span class="hidden md:inline">{myMember.is_echo_active ? 'Veille' : 'Sur demande'}</span>
				</button>
				<span class="h-4 w-px bg-current opacity-15"></span>
				<button
					type="button"
					class="h-full px-2 max-md:px-2.5 text-xs font-semibold inline-flex items-center gap-1 hover:bg-black/5 dark:hover:bg-white/5 transition"
					on:click|stopPropagation={togglePartnerPopover}
					title={`Réglages personnels de Mon Écho #${partnerNum}`}
					aria-label={`Réglages personnels de Mon Écho #${partnerNum}`}
				>
					<span><span class="hidden md:inline">Mon Écho </span>#{partnerNum}</span>
					{#if partnerBadge}
						<span class="hidden lg:inline text-[10px] font-normal opacity-80">
							{partnerBadge.icon}
						</span>
					{/if}
				</button>
			</div>

			{#if showPartnerPopover}
				<div
					style={partnerPopoverStyle}
					class="top-full mt-2 absolute max-h-[min(75dvh,28rem)] overflow-y-auto p-3.5 rounded-xl shadow-xl bg-white dark:bg-gray-900 border border-gray-200 dark:border-gray-800 text-xs z-50"
					role="dialog"
					aria-label={`Réglages personnels Mon Écho #${partnerNum}`}
				>
					<div class="flex items-center justify-between pb-2 mb-2.5 border-b border-gray-100 dark:border-gray-800">
						<span class="font-semibold text-gray-900 dark:text-white">
							Mon Écho #{partnerNum} (Privée)
						</span>
						{#if savingPartner}
							<Spinner className="size-3.5" />
						{/if}
					</div>

					<div class="space-y-3">
						<!-- Toggle Veille / Sur demande -->
						<div class="grid grid-cols-2 gap-1.5">
							<button
								type="button"
								class="px-2 py-1.5 max-md:py-2 max-md:min-h-9 rounded-lg border text-center transition {!myMember.is_echo_active
									? 'border-gray-400 bg-gray-100 dark:bg-gray-800 font-semibold text-gray-900 dark:text-white'
									: 'border-gray-200 dark:border-gray-800 text-gray-500 hover:bg-gray-50 dark:hover:bg-gray-800'}"
								disabled={savingPartner}
								title="Sur demande : Écho #k ne propose rien spontanément ; le dialogue privé et « Réponds pour moi » restent disponibles."
								on:click={() => applySettingsUpdate({ is_echo_active: false }, 'partner')}
							>
								⚪ Sur demande
							</button>
							<button
								type="button"
								class="px-2 py-1.5 max-md:py-2 max-md:min-h-9 rounded-lg border text-center transition {myMember.is_echo_active
									? 'border-amber-500 bg-amber-500/15 font-semibold text-amber-800 dark:text-amber-200'
									: 'border-gray-200 dark:border-gray-800 text-gray-500 hover:bg-gray-50 dark:hover:bg-gray-800'}"
								disabled={savingPartner}
								title="Veille : Écho #k lit le canal et peut vous proposer spontanément une intervention."
								on:click={() => applySettingsUpdate({ is_echo_active: true }, 'partner')}
							>
								👂 Veille
							</button>
						</div>

						<!-- Niveau cognitif personnel -->
						<div>
							<div class="text-[11px] font-medium text-gray-500 dark:text-gray-400 mb-1">
								Niveau cognitif personnel
							</div>
							<div class="grid grid-cols-2 gap-1.5">
								{#each cognitiveModelsList as m (m.key)}
									{@const active = partnerModelKey === m.key}
									<button
										type="button"
										class="px-2 py-1 max-md:py-2 max-md:min-h-9 rounded-lg border text-left flex items-center gap-1.5 transition {active
											? 'border-amber-500 bg-amber-500/10 font-semibold text-gray-900 dark:text-white'
											: 'border-gray-200 dark:border-gray-800 text-gray-600 dark:text-gray-300 hover:bg-gray-50 dark:hover:bg-gray-800'}"
										disabled={savingPartner}
										on:click={() =>
											applySettingsUpdate({ cognitive_policy: `AUTO:${m.key}` }, 'partner')}
									>
										<span>{m.icon}</span>
										<span>{m.label}</span>
									</button>
								{/each}
							</div>
						</div>

						<!-- Réflexion & Max Tokens personnels -->
						<div class="grid grid-cols-2 gap-2">
							<div>
								<label
									for="partner-thinking-select"
									class="block text-[11px] font-medium text-gray-500 dark:text-gray-400 mb-1"
								>
									Réflexion
								</label>
								<select
									id="partner-thinking-select"
									class="w-full px-2 py-1.5 max-md:py-2 max-md:min-h-9 max-md:text-base rounded-lg border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-850 text-gray-800 dark:text-gray-200"
									value={myMember.thinking_level || 'medium'}
									disabled={savingPartner}
									on:change={(e) =>
										applySettingsUpdate(
											{ thinking_level: e.currentTarget.value },
											'partner'
										)}
								>
									{#each THINKING_OPTIONS as opt (opt.value)}
										<option value={opt.value}>{opt.label}</option>
									{/each}
								</select>
							</div>

							<div>
								<label
									for="partner-max-tokens-input"
									class="block text-[11px] font-medium text-gray-500 dark:text-gray-400 mb-1"
								>
									Max Tokens
								</label>
								<div class="flex items-center gap-1">
									<input
										id="partner-max-tokens-input"
										type="number"
										min={MIN_TOKENS}
										max={MAX_TOKENS}
										step="1024"
										bind:value={partnerMaxTokensDraft}
										class="w-full px-2 py-1.5 max-md:py-2 max-md:min-h-9 max-md:text-base rounded-lg border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-850 text-gray-800 dark:text-gray-200 font-mono"
										disabled={savingPartner}
										on:keydown={(e) => {
											if (e.key === 'Enter') {
												const val = clampTokens(partnerMaxTokensDraft);
												partnerMaxTokensDraft = val;
												void applySettingsUpdate(
													{ max_output_tokens: val },
													'partner'
												);
											}
										}}
									/>
									<button
										type="button"
										class="px-2 py-1.5 max-md:py-2 max-md:min-h-9 rounded-lg bg-gray-100 dark:bg-gray-800 hover:bg-gray-200 dark:hover:bg-gray-700 text-[11px] font-medium"
										disabled={savingPartner}
										on:click={() => {
											const val = clampTokens(partnerMaxTokensDraft);
											partnerMaxTokensDraft = val;
											void applySettingsUpdate({ max_output_tokens: val }, 'partner');
										}}
									>
										OK
									</button>
								</div>
							</div>
						</div>
					</div>
				</div>
			{/if}
		</div>
	{/if}
</div>
