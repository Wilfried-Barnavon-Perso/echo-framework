<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import { toast } from 'svelte-sonner';
	import { config, user } from '$lib/stores';
	import { updateMyProfile } from '$lib/apis/admin';
	import Badge from '$lib/components/common/Badge.svelte';
	import UserProfileImage from './UserProfileImage.svelte';

	const i18n = getContext<Writable<I18nInstance>>('i18n');
	const openMfaManagement = getContext<(() => void) | undefined>('showMfaManagement');

	let name = $state('');
	let gender = $state<'X' | 'M' | 'F'>('X');
	let profileImageUrl = $state('/static/user-echo-neutre.png');
	let saving = $state(false);

	const isSso = $derived(Boolean($config?.features?.auth_trusted_header));
	const canManageMfa = $derived(!isSso && Boolean($config?.features?.enable_mfa));

	$effect(() => {
		if (!$user) return;
		name = $user.name ?? '';
		const g = String($user.gender ?? 'X').toUpperCase();
		gender = g === 'M' || g === 'F' ? g : 'X';
		profileImageUrl = $user.profile_image_url ?? '/static/user-echo-neutre.png';
	});

	async function saveProfile(event: SubmitEvent) {
		event.preventDefault();
		saving = true;
		try {
			const token = typeof localStorage !== 'undefined' ? (localStorage.getItem('token') ?? '') : '';
			const updated = await updateMyProfile(token, {
				name: name.trim(),
				profile_image_url: profileImageUrl,
				gender
			});
			user.update((prev) => (prev ? { ...prev, ...updated, gender } : updated));
			toast.success($i18n.t('echo.settings.profile_saved', { defaultValue: 'Profil mis à jour.' }));
		} catch {
			toast.error($i18n.t('echo.settings.profile_save_error', { defaultValue: 'Échec de la mise à jour du profil.' }));
		} finally {
			saving = false;
		}
	}
</script>

<form onsubmit={saveProfile} class="space-y-4 text-xs text-gray-800 dark:text-gray-200">
	<div class="flex items-center justify-between gap-2">
		<h3 class="text-sm font-semibold text-gray-900 dark:text-gray-100">
			{$i18n.t('echo.settings.tab_account', { defaultValue: 'Compte' })}
		</h3>
		<Badge tone={isSso ? 'info' : 'neutral'}>
			{isSso ? 'SSO' : $i18n.t('echo.settings.auth_local', { defaultValue: 'Local' })}
		</Badge>
	</div>

	<UserProfileImage bind:profileImageUrl userId={$user?.id ?? ''} {name} {gender} />

	<div class="space-y-3 rounded-xl border border-gray-200/80 p-3.5 dark:border-gray-800">
		<div class="space-y-1">
			<label for="settings-account-name" class="block font-medium">
				{$i18n.t('echo.settings.account_name', { defaultValue: 'Nom d’affichage' })}
			</label>
			<input
				id="settings-account-name"
				name="name"
				type="text"
				autocomplete="name"
				bind:value={name}
				required
				class="w-full rounded-lg border border-gray-200 bg-white px-3 py-1.5 text-xs outline-none focus:border-gray-400 dark:border-gray-700 dark:bg-gray-800"
			/>
		</div>

		<div class="space-y-1">
			<label for="settings-account-email" class="block font-medium">
				{$i18n.t('echo.settings.account_email', { defaultValue: 'Adresse e-mail' })}
			</label>
			<input
				id="settings-account-email"
				name="email"
				type="email"
				autocomplete="email"
				readonly
				value={$user?.email ?? ''}
				class="w-full rounded-lg border border-gray-200 bg-gray-50 px-3 py-1.5 text-xs text-gray-500 dark:border-gray-700 dark:bg-gray-800/60 dark:text-gray-400"
			/>
		</div>

		<div class="space-y-1">
			<label for="settings-account-gender" class="block font-medium">
				{$i18n.t('echo.settings.account_gender', { defaultValue: 'Genre grammatical' })}
			</label>
			<select
				id="settings-account-gender"
				name="gender"
				bind:value={gender}
				class="w-full rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 text-xs outline-none focus:border-gray-400 dark:border-gray-700 dark:bg-gray-800"
			>
				<option value="X">{$i18n.t('echo.audio.gender_neutral', { defaultValue: 'Neutre (X)' })}</option>
				<option value="M">{$i18n.t('echo.audio.gender_male', { defaultValue: 'Masculin (M)' })}</option>
				<option value="F">{$i18n.t('echo.audio.gender_female', { defaultValue: 'Féminin (F)' })}</option>
			</select>
		</div>
	</div>

	{#if canManageMfa}
		<div class="flex items-center justify-between gap-3 rounded-xl border border-gray-200/80 p-3.5 dark:border-gray-800">
			<div>
				<div class="font-medium">
					{$i18n.t('echo.settings.mfa_title', { defaultValue: 'Authentification multi-facteurs (MFA)' })}
				</div>
				<div class="text-[11px] text-gray-500 dark:text-gray-400">
					{$i18n.t('echo.settings.mfa_desc', { defaultValue: 'Gérer les clés TOTP et codes de récupération.' })}
				</div>
			</div>
			<button
				type="button"
				onclick={() => openMfaManagement?.()}
				disabled={!openMfaManagement}
				class="rounded-lg border border-gray-200 px-3 py-1.5 text-xs hover:bg-gray-50 disabled:opacity-50 dark:border-gray-700 dark:hover:bg-gray-800"
			>
				{$i18n.t('echo.settings.mfa_manage', { defaultValue: 'Configurer' })}
			</button>
		</div>
	{/if}

	<div class="flex justify-end">
		<button
			type="submit"
			disabled={saving}
			class="rounded-lg bg-gray-900 px-4 py-1.5 text-xs font-medium text-white hover:bg-black disabled:opacity-50 dark:bg-gray-100 dark:text-gray-900 dark:hover:bg-white"
		>
			{$i18n.t('echo.settings.save', { defaultValue: 'Enregistrer' })}
		</button>
	</div>
</form>
