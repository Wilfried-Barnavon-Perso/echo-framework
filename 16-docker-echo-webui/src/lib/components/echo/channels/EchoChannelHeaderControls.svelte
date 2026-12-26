<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 -->
<script lang="ts">
	import { goto } from '$app/navigation';
	import { onDestroy, onMount, getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as i18nType } from 'i18next';
	import { toast } from 'svelte-sonner';
	import EchoAvatar from '$lib/components/echo/ui/EchoAvatar.svelte';
	import EchoSpinner from '$lib/components/echo/ui/EchoSpinner.svelte';
	import EchoTooltip from '$lib/components/echo/ui/EchoTooltip.svelte';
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
		computeClampedPopoverStyle,
		echoActiveChannelStates,
		echoPartnerWhispers,
		refreshEchoChannelState,
		refreshEchoChannels
	} from '$lib/stores/echo';

	export let chatId: string = '';

	const i18n: Writable<i18nType> = getContext('i18n');
	const MAX_MEMBERS = 8;

	let mounted = false;
	let loadedChatId = '';

	let showEcho0Popover = false;
	let echo0PopoverStyle = '';
	let echo0AnchorRef: HTMLDivElement | null = null;

	let savingEcho0 = false;
	let savingPartner = false;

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

	const ensureStateLoaded = async (cid: string) => {
		const clean = (cid || '').trim();
		if (!clean) return;
		await refreshEchoChannelState(clean);
	};

	$: normalizedChatId = (chatId || '').trim();
	$: if (mounted && normalizedChatId && normalizedChatId !== loadedChatId) {
		loadedChatId = normalizedChatId;
		showEcho0Popover = false;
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
		echo0_mode: 'mention'
	};
	$: myMember = channelState?.my_member ?? null;
	$: isMaster = Boolean(channelState && $user?.id && channelState.master_uid === $user.id);

	const updatePopoverPositions = () => {
		if (showEcho0Popover && echo0AnchorRef) {
			echo0PopoverStyle = computeClampedPopoverStyle(echo0AnchorRef, 368);
		}
	};

	const toggleEcho0Popover = () => {
		showEcho0Popover = !showEcho0Popover;
		if (showEcho0Popover) {
			confirmDeleteChannel = false;
			confirmLeaveChannel = false;
			echo0PopoverStyle = computeClampedPopoverStyle(echo0AnchorRef, 368);
		}
	};

	const handleWindowClick = (e: MouseEvent) => {
		if (!showEcho0Popover || !echo0AnchorRef) return;
		const path = typeof e.composedPath === 'function' ? e.composedPath() : [];
		const target = e.target as Node | null;
		const clickedInside =
			path.includes(echo0AnchorRef) || (target !== null && echo0AnchorRef.contains(target));
		if (!clickedInside) {
			showEcho0Popover = false;
		}
	};

	const handleWindowKeyDown = (e: KeyboardEvent) => {
		if (e.key === 'Escape') {
			showEcho0Popover = false;
		}
	};

	const applySettingsUpdate = async (
		updates: EchoChannelSettingsUpdate,
		target: 'echo0' | 'partner'
	) => {
		if (!normalizedChatId) return;
		const token = getEchoToken();
		if (target === 'echo0') savingEcho0 = true;
		else savingPartner = true;
		try {
			const updated = await updateEchoChannelSettings(token, normalizedChatId, updates);
			echoActiveChannelStates.update((all) => ({ ...all, [normalizedChatId]: updated }));
		} catch (err: any) {
			toast.error(err?.message || $i18n.t('echo.channels.settings_update_error'));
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
		loadingInvitable = true;
		try {
			const allUsers = await listEchoInvitableUsers(token);
			const existingUids = new Set(activeOrPendingMembers.map((m) => m.user_id));
			invitableUsers = allUsers.filter((u) => !existingUids.has(u.id));
		} catch (err: any) {
			invitableUsers = [];
			toast.error(err?.message || $i18n.t('echo.channels.users_load_error'));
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
			toast.warning($i18n.t('echo.channels.max_capacity_reached', { max: MAX_MEMBERS }));
			return;
		}
		inviteSelectedIds = [...inviteSelectedIds, uid];
	};

	const handleSendInvites = async () => {
		if (!normalizedChatId || inviteSelectedIds.length === 0) return;
		const token = getEchoToken();
		sendingInvites = true;
		try {
			const updated = await inviteEchoChannelMembers(token, normalizedChatId, inviteSelectedIds);
			echoActiveChannelStates.update((all) => ({ ...all, [normalizedChatId]: updated }));
			inviteSelectedIds = [];
			showInvitePicker = false;
			toast.success($i18n.t('echo.channels.invites_sent'));
		} catch (err: any) {
			toast.error(err?.message || $i18n.t('echo.channels.invites_send_error'));
		} finally {
			sendingInvites = false;
		}
	};

	const handleRemoveMember = async (targetUid: string) => {
		if (!normalizedChatId || !targetUid) return;
		const token = getEchoToken();
		removingUid = targetUid;
		try {
			await removeEchoChannelMember(token, normalizedChatId, targetUid);
			await refreshEchoChannelState(normalizedChatId, token);
			toast.success($i18n.t('echo.channels.member_removed'));
		} catch (err: any) {
			toast.error(err?.message || $i18n.t('echo.channels.member_remove_error'));
		} finally {
			removingUid = '';
		}
	};

	const handleLeaveChannel = async () => {
		if (!normalizedChatId) return;
		const token = getEchoToken();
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
			toast.success($i18n.t('echo.channels.left_success'));
			await goto('/');
		} catch (err: any) {
			toast.error(err?.message || $i18n.t('echo.channels.leave_error'));
		} finally {
			leavingChannel = false;
			confirmLeaveChannel = false;
		}
	};

	const handleDeleteChannel = async () => {
		if (!normalizedChatId) return;
		const token = getEchoToken();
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
			toast.success($i18n.t('echo.channels.deleted_success'));
			await goto('/');
		} catch (err: any) {
			toast.error(err?.message || $i18n.t('echo.channels.delete_error'));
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
				<EchoTooltip
					content={`${member.name}${member.role === 'master' ? ` (${$i18n.t('echo.channels.role_master')})` : ''}${
						member.status === 'pending' ? ` · ${$i18n.t('echo.channels.status_pending')}` : ''
					}${member.is_echo_active && member.echo_number ? ` · ${$i18n.t('echo.channels.echo_standby_badge', { num: member.echo_number })}` : ''}`}
					className="inline-flex shrink-0"
				>
					<div
						class="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-lg text-[11px] {member.status ===
						'pending'
							? 'opacity-55 border border-dashed border-gray-300 dark:border-gray-600'
							: 'bg-white/80 dark:bg-gray-900/70 border border-gray-200/70 dark:border-gray-700/70'}"
					>
						<EchoAvatar
							src={member.profile_image_url || undefined}
							className="size-4 !rounded-full shrink-0"
						/>
						{#if member.role === 'master'}
							<span class="text-[10px] leading-none" aria-label={$i18n.t('echo.channels.role_master')}>👑</span>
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
				</EchoTooltip>
			{/each}
		</div>
	{/if}

	<!-- 2. Contrôle & Popover Écho #0 -->
	<div class="relative flex items-center" bind:this={echo0AnchorRef}>
		<button
			type="button"
			class="h-[1.875rem] max-md:h-9 inline-flex items-center gap-1.5 px-2.5 max-md:px-2 text-xs font-medium rounded-xl border border-gray-200/80 dark:border-gray-700/80 bg-gray-100/80 dark:bg-gray-800/80 hover:bg-gray-200/70 dark:hover:bg-gray-700/80 text-gray-800 dark:text-gray-200 transition shadow-xs select-none"
			on:click|stopPropagation={toggleEcho0Popover}
			title={`Écho #0 — ${echo0Config.echo0_mode === 'autonomous' ? $i18n.t('echo.channels.mode_autonomous') : $i18n.t('echo.channels.mode_mention_short')} · ${$i18n.t('echo.channels.echo0_settings_hint')}`}
			aria-label={`Écho #0 — ${echo0Config.echo0_mode === 'autonomous' ? $i18n.t('echo.channels.mode_autonomous') : $i18n.t('echo.channels.mode_mention_short')}`}
			aria-expanded={showEcho0Popover}
			aria-haspopup="dialog"
		>
			<span class="font-semibold"><span class="hidden md:inline">Écho{' '}</span>#0</span>
			<span
				class="px-1.5 py-0.2 rounded-md text-[10px] font-semibold {echo0Config.echo0_mode ===
				'autonomous'
					? 'bg-emerald-500/15 text-emerald-700 dark:text-emerald-300'
					: 'bg-indigo-500/15 text-indigo-700 dark:text-indigo-300'}"
			>
				{#if echo0Config.echo0_mode === 'autonomous'}
					<span>👂</span><span class="hidden md:inline">{' '}{$i18n.t('echo.channels.mode_autonomous')}</span>
				{:else}
					<span>@</span><span class="hidden md:inline">{' '}{$i18n.t('echo.channels.mode_mention_word')}</span>
				{/if}
			</span>
		</button>

		{#if showEcho0Popover}
			<div
				style={echo0PopoverStyle}
				class="top-full mt-2 absolute max-h-[min(78dvh,34rem)] overflow-y-auto p-3.5 rounded-xl shadow-xl bg-white dark:bg-gray-900 border border-gray-200 dark:border-gray-800 text-xs z-50"
				role="dialog"
				aria-label={$i18n.t('echo.channels.echo0_dialog_aria')}
			>
				<div class="flex items-center justify-between pb-2 mb-2.5 border-b border-gray-100 dark:border-gray-800">
					<div class="flex items-center gap-1.5">
						<span class="font-semibold text-gray-900 dark:text-white">{$i18n.t('echo.channels.echo0_panel_title')}</span>
						{#if savingEcho0}
							<EchoSpinner className="size-3.5" />
						{/if}
					</div>
					<span class="text-[10px] px-1.5 py-0.5 rounded bg-gray-100 dark:bg-gray-800 text-gray-500">
						{isMaster ? $i18n.t('echo.channels.role_master') : $i18n.t('echo.channels.readonly')}
					</span>
				</div>

				<!-- Posture Écho #0 -->
				<div class="space-y-3">
					<div>
						<div class="text-[11px] font-medium text-gray-500 dark:text-gray-400 mb-1">{$i18n.t('echo.channels.posture_label')}</div>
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
									{$i18n.t('echo.channels.mode_on_mention')}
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
									{$i18n.t('echo.channels.mode_autonomous_emoji')}
								</button>
							</div>
						{:else}
							<div class="px-2.5 py-1.5 rounded-lg bg-gray-50 dark:bg-gray-850 text-gray-700 dark:text-gray-300">
								{echo0Config.echo0_mode === 'autonomous' ? $i18n.t('echo.channels.mode_autonomous_readonly') : $i18n.t('echo.channels.mode_mention_readonly')}
							</div>
						{/if}
					</div>

					<!-- Participants & Invitations -->
					<div class="pt-2 border-t border-gray-100 dark:border-gray-800">
						<div class="flex items-center justify-between mb-1.5">
							<span class="text-[11px] font-semibold text-gray-700 dark:text-gray-300">
								{$i18n.t('echo.channels.participants_count', { count: joinedMembers.length, max: MAX_MEMBERS })}
							</span>
							{#if isMaster && activeOrPendingMembers.length < MAX_MEMBERS}
								<button
									type="button"
									class="px-2 py-0.5 max-md:py-2 max-md:min-h-9 rounded-md bg-indigo-500/10 text-indigo-600 dark:text-indigo-300 hover:bg-indigo-500/20 font-medium transition"
									on:click={openInvitePicker}
								>
									{showInvitePicker ? $i18n.t('echo.common.close') : $i18n.t('echo.channels.invite_btn')}
								</button>
							{/if}
						</div>

						{#if isMaster && showInvitePicker}
							<div class="mb-2.5 p-2 rounded-lg border border-indigo-500/30 bg-indigo-500/5 space-y-2">
								{#if loadingInvitable}
									<div class="flex items-center gap-1.5 text-[11px] text-gray-500 py-1">
										<EchoSpinner className="size-3.5" />
										<span>{$i18n.t('echo.common.loading')}</span>
									</div>
								{:else if invitableUsers.length === 0}
									<div class="text-[11px] text-gray-400">{$i18n.t('echo.channels.no_user_to_invite')}</div>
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
											? $i18n.t('echo.channels.sending')
											: $i18n.t('echo.channels.send_invites_count', { count: inviteSelectedIds.length })}
									</button>
								{/if}
							</div>
						{/if}

						<div class="space-y-1 max-h-36 overflow-y-auto">
							{#each activeOrPendingMembers as member (member.user_id)}
								<div class="flex items-center justify-between gap-2 px-2 py-1 rounded-lg bg-gray-50/80 dark:bg-gray-850/80">
									<div class="flex items-center gap-1.5 min-w-0">
										<EchoAvatar
											src={member.profile_image_url || undefined}
											className="size-4 !rounded-full shrink-0"
										/>
										<span class="truncate font-medium text-gray-800 dark:text-gray-200">
											{member.role === 'master' ? '👑 ' : ''}{member.name}
										</span>
										{#if member.status === 'pending'}
											<span class="text-[10px] text-amber-500">{$i18n.t('echo.channels.pending_parens')}</span>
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
											{removingUid === member.user_id ? '...' : $i18n.t('echo.channels.remove_btn')}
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
									on:click|stopPropagation={() => (confirmDeleteChannel = true)}
								>
									{$i18n.t('echo.channels.delete_channel')}
								</button>
							{:else}
								<span class="text-[11px] text-red-600 dark:text-red-400 mr-auto">{$i18n.t('echo.channels.confirm_question')}</span>
								<button
									type="button"
									class="px-2 py-1 max-md:py-2 max-md:min-h-9 rounded-lg text-[11px] bg-gray-100 dark:bg-gray-800"
									disabled={deletingChannel}
									on:click|stopPropagation={() => (confirmDeleteChannel = false)}
								>
									{$i18n.t('echo.common.cancel')}
								</button>
								<button
									type="button"
									class="px-2.5 py-1 max-md:py-2 max-md:min-h-9 rounded-lg text-[11px] font-semibold bg-red-600 hover:bg-red-500 text-white"
									disabled={deletingChannel}
									on:click={handleDeleteChannel}
								>
									{deletingChannel ? $i18n.t('echo.channels.deleting') : $i18n.t('echo.common.confirm')}
								</button>
							{/if}
						{:else if myMember?.status === 'joined'}
							{#if !confirmLeaveChannel}
								<button
									type="button"
									class="px-2.5 py-1 max-md:py-2 max-md:min-h-9 rounded-lg text-[11px] font-medium text-red-600 dark:text-red-400 hover:bg-red-500/10 transition"
									on:click|stopPropagation={() => (confirmLeaveChannel = true)}
								>
									{$i18n.t('echo.channels.leave_channel')}
								</button>
							{:else}
								<span class="text-[11px] text-red-600 dark:text-red-400 mr-auto">{$i18n.t('echo.channels.leave_question')}</span>
								<button
									type="button"
									class="px-2 py-1 max-md:py-2 max-md:min-h-9 rounded-lg text-[11px] bg-gray-100 dark:bg-gray-800"
									disabled={leavingChannel}
									on:click|stopPropagation={() => (confirmLeaveChannel = false)}
								>
									{$i18n.t('echo.common.cancel')}
								</button>
								<button
									type="button"
									class="px-2.5 py-1 max-md:py-2 max-md:min-h-9 rounded-lg text-[11px] font-semibold bg-red-600 hover:bg-red-500 text-white"
									disabled={leavingChannel}
									on:click={handleLeaveChannel}
								>
									{leavingChannel ? $i18n.t('echo.channels.leaving') : $i18n.t('echo.common.confirm')}
								</button>
							{/if}
						{/if}
					</div>
				</div>
			</div>
		{/if}
	</div>

	<!-- 3. Bouton personnel Mon Écho #k -->
	{#if myMember && myMember.status === 'joined'}
		{@const partnerNum = myMember.echo_number || 1}
		<button
			type="button"
			class="h-[1.875rem] max-md:h-9 inline-flex items-center gap-1.5 px-2.5 max-md:px-2 text-xs font-medium rounded-xl border transition shadow-xs select-none disabled:opacity-60 {myMember.is_echo_active
				? 'border-amber-500/40 bg-amber-500/10 hover:bg-amber-500/15 text-amber-800 dark:text-amber-200'
				: 'border-gray-200/80 dark:border-gray-700/80 bg-gray-100/80 dark:bg-gray-800/80 hover:bg-gray-200/70 dark:hover:bg-gray-700/80 text-gray-700 dark:text-gray-300'}"
			disabled={savingPartner}
			on:click|stopPropagation={() =>
				applySettingsUpdate({ is_echo_active: !myMember?.is_echo_active }, 'partner')}
			title={myMember.is_echo_active
				? $i18n.t('echo.channels.my_echo_active_title', { num: partnerNum })
				: $i18n.t('echo.channels.my_echo_idle_title', { num: partnerNum })}
			aria-label={myMember.is_echo_active
				? $i18n.t('echo.channels.my_echo_active_aria', { num: partnerNum })
				: $i18n.t('echo.channels.my_echo_idle_aria', { num: partnerNum })}
		>
			<span>{myMember.is_echo_active ? '👂' : '⚪'}</span>
			<span class="hidden md:inline">{myMember.is_echo_active ? $i18n.t('echo.channels.standby_short') : $i18n.t('echo.channels.on_demand_short')}</span>
			<span class="opacity-45" aria-hidden="true">·</span>
			<span class="font-semibold"><span class="hidden md:inline">{$i18n.t('echo.channels.my_echo_prefix')}{' '}</span>#{partnerNum}</span>
			{#if savingPartner}
				<EchoSpinner className="size-3" />
			{/if}
		</button>
	{/if}
</div>
