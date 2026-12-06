<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 -->
<script lang="ts">
	import { goto } from '$app/navigation';
	import { tick } from 'svelte';
	import { toast } from 'svelte-sonner';
	import Modal from '$lib/components/common/Modal.svelte';
	import Spinner from '$lib/components/common/Spinner.svelte';
	import ProfileImage from '$lib/components/chat/Messages/ProfileImage.svelte';
	import { getEchoToken } from '$lib/apis/echo';
	import {
		createEchoChannel,
		listEchoInvitableUsers,
		type EchoChannelInvitableUser
	} from '$lib/apis/echo/channels';
	import { echoActiveChannelStates, refreshEchoChannels } from '$lib/stores/echo';

	export let show = false;

	const MAX_TOTAL_MEMBERS = 8;
	const MAX_INVITES = MAX_TOTAL_MEMBERS - 1;

	let title = '';
	let echo0Mode: 'mention' | 'autonomous' = 'mention';
	let searchQuery = '';
	let invitableUsers: EchoChannelInvitableUser[] = [];
	let selectedIds: string[] = [];
	let loadingUsers = false;
	let submitting = false;
	let wasOpen = false;
	let titleInputEl: HTMLInputElement | null = null;

	const genderBadge = (gender?: string): string => {
		const g = (gender || '').toUpperCase();
		if (g === 'M') return '♂';
		if (g === 'F') return '♀';
		return '';
	};

	const loadUsers = async () => {
		const token = getEchoToken();
		if (!token) return;
		loadingUsers = true;
		try {
			invitableUsers = await listEchoInvitableUsers(token);
		} catch (err: any) {
			invitableUsers = [];
			toast.error(err?.message || 'Impossible de charger les utilisateurs invitables.');
		} finally {
			loadingUsers = false;
		}
	};

	$: if (show && !wasOpen) {
		wasOpen = true;
		title = '';
		echo0Mode = 'mention';
		searchQuery = '';
		selectedIds = [];
		submitting = false;
		void loadUsers();
		void tick().then(() => titleInputEl?.focus());
	} else if (!show && wasOpen) {
		wasOpen = false;
	}

	$: normalizedQuery = searchQuery.trim().toLowerCase();
	$: filteredUsers = normalizedQuery
		? invitableUsers.filter((u) => (u.name || '').toLowerCase().includes(normalizedQuery))
		: invitableUsers;

	const toggleUser = (uid: string) => {
		if (selectedIds.includes(uid)) {
			selectedIds = selectedIds.filter((id) => id !== uid);
			return;
		}
		if (selectedIds.length >= MAX_INVITES) {
			toast.warning(`Capacité maximale atteinte (${MAX_TOTAL_MEMBERS} participants au total).`);
			return;
		}
		selectedIds = [...selectedIds, uid];
	};

	const handleSubmit = async () => {
		const cleanTitle = title.trim();
		if (!cleanTitle) {
			toast.error('Veuillez saisir un nom pour le canal.');
			titleInputEl?.focus();
			return;
		}
		const token = getEchoToken();
		if (!token) {
			toast.error('Session expirée : veuillez vous reconnecter.');
			return;
		}
		submitting = true;
		try {
			const created = await createEchoChannel(token, {
				title: cleanTitle,
				invite_user_ids: selectedIds,
				echo0_mode: echo0Mode
			});
			if (created?.channel_id) {
				echoActiveChannelStates.update((all) => ({
					...all,
					[created.channel_id]: created
				}));
			}
			await refreshEchoChannels(token);
			show = false;
			toast.success(`Canal « ${created?.title || cleanTitle} » créé.`);
			if (created?.channel_id) {
				await goto(`/c/${created.channel_id}`);
			}
		} catch (err: any) {
			toast.error(err?.message || 'Impossible de créer le canal.');
		} finally {
			submitting = false;
		}
	};
</script>

<Modal size="sm" bind:show ariaLabel="Créer un canal ECHO">
	<div class="p-5 text-gray-900 dark:text-gray-100">
		<div class="flex items-center justify-between pb-3 border-b border-gray-100 dark:border-gray-800">
			<div class="flex items-center gap-2">
				<span class="text-base font-semibold">Nouveau Canal ECHO</span>
				<span
					class="px-2 py-0.5 text-[11px] font-medium rounded-full bg-indigo-500/10 text-indigo-600 dark:text-indigo-300 border border-indigo-500/20"
				>
					Multi-utilisateurs
				</span>
			</div>
			<button
				type="button"
				class="inline-flex items-center justify-center p-1.5 max-md:size-9 rounded-lg text-gray-400 hover:text-gray-700 dark:hover:text-gray-200 hover:bg-gray-100 dark:hover:bg-gray-800 transition"
				on:click={() => (show = false)}
				aria-label="Fermer"
			>
				<svg class="size-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
					<path stroke-linecap="round" stroke-linejoin="round" d="M6 18L18 6M6 6l12 12" />
				</svg>
			</button>
		</div>

		<form class="mt-4 space-y-4" on:submit|preventDefault={handleSubmit}>
			<!-- Nom du canal -->
			<div>
				<label
					for="echo-channel-title-input"
					class="block text-xs font-medium text-gray-700 dark:text-gray-300 mb-1.5"
				>
					Nom du canal
				</label>
				<input
					id="echo-channel-title-input"
					bind:this={titleInputEl}
					bind:value={title}
					type="text"
					maxlength="200"
					placeholder="Ex. Architecture, Veille, Projet..."
					class="w-full px-3 py-2 max-md:py-2 text-sm max-md:text-base rounded-xl border border-gray-200 dark:border-gray-700 bg-gray-50/80 dark:bg-gray-850 text-gray-900 dark:text-gray-100 placeholder-gray-400 focus:outline-none focus:ring-2 focus:ring-indigo-500/40 focus:border-indigo-500"
					disabled={submitting}
				/>
			</div>

			<!-- Posture initiale d'Écho #0 -->
			<div>
				<div class="text-xs font-medium text-gray-700 dark:text-gray-300 mb-1.5">
					Posture initiale d’Écho #0
				</div>
				<div class="grid grid-cols-2 gap-2">
					<button
						type="button"
						class="flex flex-col items-start p-2.5 rounded-xl border text-left transition {echo0Mode ===
						'mention'
							? 'border-indigo-500 bg-indigo-500/10 text-indigo-700 dark:text-indigo-200'
							: 'border-gray-200 dark:border-gray-800 bg-gray-50/60 dark:bg-gray-850/60 text-gray-600 dark:text-gray-400 hover:bg-gray-100 dark:hover:bg-gray-800'}"
						on:click={() => (echo0Mode = 'mention')}
						disabled={submitting}
					>
						<span class="text-xs font-semibold flex items-center gap-1">
							<span>@</span>
							<span>Sur appel</span>
							<span class="text-[11px] font-normal opacity-80">(Recommandé)</span>
						</span>
						<span class="text-[11px] mt-0.5 opacity-80 leading-tight">
							Répond uniquement sur @Écho, /commande ou réponse directe.
						</span>
					</button>

					<button
						type="button"
						class="flex flex-col items-start p-2.5 rounded-xl border text-left transition {echo0Mode ===
						'autonomous'
							? 'border-indigo-500 bg-indigo-500/10 text-indigo-700 dark:text-indigo-200'
							: 'border-gray-200 dark:border-gray-800 bg-gray-50/60 dark:bg-gray-850/60 text-gray-600 dark:text-gray-400 hover:bg-gray-100 dark:hover:bg-gray-800'}"
						on:click={() => (echo0Mode = 'autonomous')}
						disabled={submitting}
					>
						<span class="text-xs font-semibold flex items-center gap-1">
							<span>👂</span>
							<span>Autonome</span>
						</span>
						<span class="text-[11px] mt-0.5 opacity-80 leading-tight">
							Sentinelle silencieuse intervenant si pertinent après pause.
						</span>
					</button>
				</div>
			</div>

			<!-- Invitations -->
			<div>
				<div class="flex items-center justify-between mb-1.5">
					<span class="text-xs font-medium text-gray-700 dark:text-gray-300">
						Inviter des participants
					</span>
					<span class="text-[11px] font-mono text-gray-500 dark:text-gray-400">
						{1 + selectedIds.length} / {MAX_TOTAL_MEMBERS} participants
					</span>
				</div>

				<input
					type="text"
					bind:value={searchQuery}
					placeholder="Filtrer par nom..."
					class="w-full px-3 py-1.5 max-md:py-2 mb-2 text-xs max-md:text-base rounded-lg border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-900 text-gray-900 dark:text-gray-100 placeholder-gray-400 focus:outline-none focus:ring-1 focus:ring-indigo-500/50"
					disabled={submitting}
				/>

				<div
					class="max-h-48 overflow-y-auto rounded-xl border border-gray-200 dark:border-gray-800 divide-y divide-gray-100 dark:divide-gray-800/70 bg-gray-50/40 dark:bg-gray-950/30"
				>
					{#if loadingUsers}
						<div class="flex items-center justify-center gap-2 py-6 text-xs text-gray-500">
							<Spinner className="size-4" />
							<span>Chargement des utilisateurs...</span>
						</div>
					{:else if filteredUsers.length === 0}
						<div class="py-5 text-center text-xs text-gray-400">
							Aucun utilisateur disponible.
						</div>
					{:else}
						{#each filteredUsers as item (item.id)}
							{@const selected = selectedIds.includes(item.id)}
							{@const gSymbol = genderBadge(item.gender)}
							<button
								type="button"
								class="w-full flex items-center justify-between gap-2.5 px-3 py-2 max-md:py-2.5 max-md:min-h-10 text-left transition {selected
									? 'bg-indigo-500/10'
									: 'hover:bg-gray-100/70 dark:hover:bg-gray-800/50'}"
								on:click={() => toggleUser(item.id)}
								disabled={submitting}
							>
								<div class="flex items-center gap-2.5 min-w-0">
									<ProfileImage
										src={item.profile_image_url || undefined}
										className="size-7 !rounded-full shrink-0"
									/>
									<div class="min-w-0 flex items-center gap-1.5">
										<span class="text-xs font-medium text-gray-800 dark:text-gray-200 truncate">
											{item.name}
										</span>
										{#if gSymbol}
											<span
												class="text-[11px] px-1 py-0.2 rounded bg-gray-200/70 dark:bg-gray-800 text-gray-600 dark:text-gray-400"
											>
												{gSymbol}
											</span>
										{/if}
									</div>
								</div>
								<span
									class="size-4 rounded flex items-center justify-center border text-[10px] shrink-0 {selected
										? 'bg-indigo-600 border-indigo-600 text-white'
										: 'border-gray-300 dark:border-gray-600 bg-white dark:bg-gray-900'}"
								>
									{#if selected}✓{/if}
								</span>
							</button>
						{/each}
					{/if}
				</div>
			</div>

			<div class="flex items-center justify-end gap-2 pt-2 border-t border-gray-100 dark:border-gray-800">
				<button
					type="button"
					class="px-3.5 py-1.5 max-md:py-2 max-md:min-h-9 text-xs font-medium rounded-xl text-gray-600 dark:text-gray-300 hover:bg-gray-100 dark:hover:bg-gray-800 transition"
					on:click={() => (show = false)}
					disabled={submitting}
				>
					Annuler
				</button>
				<button
					type="submit"
					class="inline-flex items-center gap-1.5 px-4 py-1.5 max-md:py-2 max-md:min-h-9 text-xs font-semibold rounded-xl bg-indigo-600 hover:bg-indigo-500 text-white shadow-sm disabled:opacity-50 transition"
					disabled={submitting || !title.trim()}
				>
					{#if submitting}
						<Spinner className="size-3.5" />
						<span>Création...</span>
					{:else}
						<span>Créer le canal</span>
					{/if}
				</button>
			</div>
		</form>
	</div>
</Modal>
