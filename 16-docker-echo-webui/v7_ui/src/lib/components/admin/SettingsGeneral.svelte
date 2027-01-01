<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import { toast } from 'svelte-sonner';
	import { getAdminConfig, updateAdminConfig, type AdminConfigPayload } from '$lib/apis/admin';
	import type { I18nOverrides } from '$lib/utils/translationDictionary';
	import I18nSettings from './I18nSettings.svelte';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	let cfg = $state<AdminConfigPayload>({});
	let i18nOverrides = $state<I18nOverrides>({});
	let loading = $state(false);
	let saving = $state(false);

	const BOOLEAN_FIELDS = [
		{ key: 'SHOW_ADMIN_DETAILS', label: 'Afficher les coordonnées administrateur' },
		{ key: 'ENABLE_LOGIN_FORM', label: 'Activer le formulaire de connexion local' },
		{ key: 'ENABLE_SIGNUP', label: 'Autoriser l’inscription locale' },
		{ key: 'ENABLE_API_KEYS', label: 'Autoriser les clés API' },
		{ key: 'ENABLE_CHANNELS', label: 'Activer les canaux' },
		{ key: 'ENABLE_AUTOMATIONS', label: 'Activer les automatisations' },
		{ key: 'ENABLE_NOTIFICATIONS', label: 'Activer les notifications' },
		{ key: 'ENABLE_USER_STATUS', label: 'Activer le statut utilisateur' }
	] as const;

	$effect(() => {
		loading = true;
		const token = typeof localStorage !== 'undefined' ? (localStorage.getItem('token') ?? '') : '';
		void getAdminConfig(token)
			.then((res) => {
				cfg = res ?? {};
				i18nOverrides = (res?.I18N ?? {}) as I18nOverrides;
			})
			.catch(() => {
				cfg = {};
			})
			.finally(() => {
				loading = false;
			});
	});

	async function save(overridesPatch?: I18nOverrides) {
		saving = true;
		try {
			const token = typeof localStorage !== 'undefined' ? (localStorage.getItem('token') ?? '') : '';
			const payload: AdminConfigPayload = {
				...cfg,
				I18N: overridesPatch ?? i18nOverrides
			};
			cfg = await updateAdminConfig(token, payload);
			toast.success($i18n.t('echo.settings.saved', { defaultValue: 'Paramètres enregistrés.' }));
		} catch {
			toast.error($i18n.t('echo.settings.save_error', { defaultValue: 'Échec de l’enregistrement.' }));
		} finally {
			saving = false;
		}
	}
</script>

<div class="space-y-5 text-xs text-gray-800 dark:text-gray-200">
	<div class="rounded-xl border border-gray-200/80 bg-gray-50/70 px-4 py-3 text-[11px] dark:border-gray-800 dark:bg-gray-800/40">
		<strong>ECHO Framework v7.0.0</strong> — Licence souveraine <strong>Apache 2.0</strong>.
	</div>

	{#if loading}
		<p class="py-6 text-center text-gray-500">{$i18n.t('echo.shell.common.loading', { defaultValue: 'Chargement…' })}</p>
	{:else}
		<form
			onsubmit={(e) => {
				e.preventDefault();
				void save();
			}}
			class="space-y-4 rounded-xl border border-gray-200/80 p-4 dark:border-gray-800"
		>
			<div class="flex items-center justify-between gap-2">
				<h3 class="text-sm font-semibold text-gray-900 dark:text-gray-100">
					{$i18n.t('echo.admin.settings_general_title', { defaultValue: 'Configuration générale' })}
				</h3>
				<button
					type="submit"
					disabled={saving}
					class="rounded-lg bg-gray-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-black disabled:opacity-50 dark:bg-gray-100 dark:text-gray-900 dark:hover:bg-white"
				>
					{$i18n.t('echo.settings.save', { defaultValue: 'Enregistrer' })}
				</button>
			</div>

			<div class="grid gap-3 sm:grid-cols-2">
				<div class="space-y-1">
					<label for="admin-general-webui-url" class="block font-medium">WEBUI URL</label>
					<input
						id="admin-general-webui-url"
						name="WEBUI_URL"
						type="url"
						bind:value={cfg.WEBUI_URL}
						class="w-full rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 outline-none dark:border-gray-700 dark:bg-gray-800"
					/>
				</div>
				<div class="space-y-1">
					<label for="admin-general-jwt" class="block font-medium">JWT Expiration</label>
					<input
						id="admin-general-jwt"
						name="JWT_EXPIRES_IN"
						type="text"
						bind:value={cfg.JWT_EXPIRES_IN}
						class="w-full rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 outline-none dark:border-gray-700 dark:bg-gray-800"
					/>
				</div>
				<div class="space-y-1">
					<label for="admin-general-role" class="block font-medium">
						{$i18n.t('echo.admin.default_role', { defaultValue: 'Rôle par défaut' })}
					</label>
					<select
						id="admin-general-role"
						name="DEFAULT_USER_ROLE"
						bind:value={cfg.DEFAULT_USER_ROLE}
						class="w-full rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 outline-none dark:border-gray-700 dark:bg-gray-800"
					>
						<option value="pending">pending</option>
						<option value="user">user</option>
						<option value="admin">admin</option>
					</select>
				</div>
				<div class="space-y-1">
					<label for="admin-general-watermark" class="block font-medium">
						{$i18n.t('echo.admin.watermark', { defaultValue: 'Filigrane de réponse' })}
					</label>
					<input
						id="admin-general-watermark"
						name="RESPONSE_WATERMARK"
						type="text"
						bind:value={cfg.RESPONSE_WATERMARK}
						class="w-full rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 outline-none dark:border-gray-700 dark:bg-gray-800"
					/>
				</div>
			</div>

			<div class="grid gap-2 border-t border-gray-200/70 pt-3 sm:grid-cols-2 dark:border-gray-800">
				{#each BOOLEAN_FIELDS as field (field.key)}
					{@const inputId = `admin-general-${field.key.toLowerCase()}`}
					<label for={inputId} class="flex cursor-pointer items-center justify-between gap-2 py-0.5">
						<span>{field.label}</span>
						<input
							id={inputId}
							name={field.key}
							type="checkbox"
							checked={Boolean(cfg[field.key])}
							onchange={(e) => {
								cfg = { ...cfg, [field.key]: (e.currentTarget as HTMLInputElement).checked };
							}}
							class="size-4 accent-gray-900 dark:accent-white"
						/>
					</label>
				{/each}
			</div>
		</form>

		<I18nSettings bind:value={i18nOverrides} onSave={(next) => void save(next)} />
	{/if}
</div>
