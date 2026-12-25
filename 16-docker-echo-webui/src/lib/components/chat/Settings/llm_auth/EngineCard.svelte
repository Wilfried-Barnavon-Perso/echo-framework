<!-- Copyright (c) 2025-2026 Wilfried BARNAVON -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- version: 6.63.3.1 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as i18nType } from 'i18next';
	import { toast } from 'svelte-sonner';

	import type {
		EngineStatusItem,
		LlmQuotaSnapshot,
		PkceFlowState
	} from '$lib/apis/echo/llm_auth';

	import EngineQuotaPanel from './EngineQuotaPanel.svelte';
	import SchemaOptionsForm from './SchemaOptionsForm.svelte';
	import { resolveAuthComponent } from './registry';

	const i18n: Writable<i18nType> = getContext('i18n');

	export let engine: EngineStatusItem;
	export let fallbackSnapshot: LlmQuotaSnapshot;
	export let pkceFlow: PkceFlowState | null;
	export let localExpiresIn: number;
	export let credentialInputs: Record<string, string>;
	export let savingFieldKey: string | null;
	export let deletingFieldKey: string | null;
	export let startingOAuthEngine: string | null;
	export let cancellingOAuthEngine: string | null;
	export let inputClass: string;
	export let primaryBtnClass: string;
	export let secondaryBtnClass: string;
	export let onInputChange: (inputKey: string, value: string) => void;
	export let onSaveCredentials: (
		engineId: string,
		payload: { credentials: Record<string, string> }
	) => Promise<void> | void;
	export let onDeleteCredentials: (engineId: string, fieldKey?: string) => Promise<void> | void;
	export let onStartOAuth: (engineId: string) => Promise<void> | void;
	export let onCancelOAuth: (engineId: string) => Promise<void> | void;
	export let onCopyText: (text: string, successLabel: string) => void;
	export let engineOptions: Record<string, any> = {};
	export let onChangeEngineOptions:
		| ((engineId: string, nextOptions: Record<string, any>) => void)
		| undefined = undefined;
	export let isAdminScope = false;
	export let modeLabel: string | null = null;
	export let canManageInstances = false;
	export let instanceBusy = false;
	export let onCreateInstance: ((baseEngineId: string) => Promise<void> | void) | undefined =
		undefined;
	export let onRenameInstance:
		| ((engineId: string, displayName: string) => Promise<void> | void)
		| undefined = undefined;
	export let onDeleteInstance: ((engine: EngineStatusItem) => Promise<void> | void) | undefined =
		undefined;
	export let defaultExpanded = false;

	let expanded = defaultExpanded;
	let prevPkceActive = false;
	let editingName = false;
	let draftDisplayName = '';

	const startRename = () => {
		editingName = !editingName;
		if (editingName) {
			draftDisplayName = engine.display_name ?? '';
		}
	};

	const submitRename = async () => {
		if (!onRenameInstance) return;
		try {
			await onRenameInstance(engine.engine_id, draftDisplayName);
			editingName = false;
		} catch {
			// Laisse l'input ouvert en cas d'erreur
		}
	};

	const handleSaveField = (targetEngine: EngineStatusItem, fieldKey: string, pattern: string | null) => {
		const inputKey = `${targetEngine.engine_id}:${fieldKey}`;
		const raw = (credentialInputs[inputKey] ?? '').trim();
		if (!raw) return;

		if (pattern) {
			try {
				const re = new RegExp(pattern);
				if (!re.test(raw)) {
					toast.error($i18n.t('echo.llm_auth.credential_pattern_invalid'));
					return;
				}
			} catch {
				// Ignore invalid regex from backend spec
			}
		}

		void onSaveCredentials(targetEngine.engine_id, { credentials: { [fieldKey]: raw } });
	};

	const handleSaveAllFields = (targetEngine: EngineStatusItem) => {
		const creds: Record<string, string> = {};
		for (const field of targetEngine.auth_schema?.fields ?? []) {
			const inputKey = `${targetEngine.engine_id}:${field.key}`;
			const raw = (credentialInputs[inputKey] ?? '').trim();
			if (!raw) continue;
			if (field.pattern) {
				try {
					const re = new RegExp(field.pattern);
					if (!re.test(raw)) {
						toast.error($i18n.t('echo.llm_auth.credential_pattern_invalid'));
						return;
					}
				} catch {
					// Ignore invalid regex from backend spec
				}
			}
			creds[field.key] = raw;
		}
		if (Object.keys(creds).length === 0) return;

		void onSaveCredentials(targetEngine.engine_id, { credentials: creds });
	};

	const handleDeleteField = (engineId: string, fieldKey?: string) => {
		void onDeleteCredentials(engineId, fieldKey);
	};

	const handleStartOAuth = (engineId: string) => {
		void onStartOAuth(engineId);
	};

	const handleCancelOAuth = (engineId: string) => {
		void onCancelOAuth(engineId);
	};

	$: maxInstances = engine.max_instances ?? 1;
	$: isMultiInstanceCapable = maxInstances > 1;
	$: isDerivedInstance = Boolean(engine.is_instance);
	$: activeInstancesCount = engine.active_instances_count ?? 1;
	$: canAddInstance = Boolean(
		canManageInstances && !isDerivedInstance && engine.can_add_instance && onCreateInstance
	);
	$: canRenameInstance = Boolean(
		canManageInstances && (isMultiInstanceCapable || isDerivedInstance) && onRenameInstance
	);
	$: canDeleteInstance = Boolean(canManageInstances && isDerivedInstance && onDeleteInstance);
	$: if (!canRenameInstance && editingName) {
		editingName = false;
	}

	$: formatRole = (role: string): string => {
		const key = `echo.engines.roles.${role}`;
		const translated = $i18n.t(key);
		return translated && translated !== key ? translated : role;
	};

	$: auth = engine.auth ?? { configured: false, auth_required: false };
	$: isConnected = Boolean(auth.configured || auth.oauth_connected);
	// Ouverture automatique à l'activation d'un flux PKCE pour ce moteur (sans forcer la réouverture au polling).
	$: isPkceActiveForEngine = Boolean(
		pkceFlow?.active && (!pkceFlow.engine_id || pkceFlow.engine_id === engine.engine_id)
	);
	$: if (isPkceActiveForEngine && !prevPkceActive) {
		expanded = true;
	}
	$: prevPkceActive = isPkceActiveForEngine;
	$: rawOptions = engine.options ?? engine.custom_options ?? [];
	$: hasEngineScopedOptions = rawOptions.some((opt) => (opt.scope ?? 'engine') === 'engine');
	$: authComponent = resolveAuthComponent(engine);
	$: authProps =
		engine.auth_schema?.mode === 'pkce_ssh' || engine.auth_schema?.mode === 'oauth2_pkce'
			? {
					engine,
					pkceFlow,
					localExpiresIn,
					starting: startingOAuthEngine === engine.engine_id,
					cancelling: cancellingOAuthEngine === engine.engine_id,
					disconnecting: deletingFieldKey === `${engine.engine_id}:__all__`,
					credentialInputs,
					savingFieldKey,
					deletingFieldKey,
					inputClass,
					primaryBtnClass,
					secondaryBtnClass,
					onInputChange,
					onSaveField: handleSaveField,
					onSaveAllFields: handleSaveAllFields,
					onDeleteField: handleDeleteField,
					onStartOAuth: handleStartOAuth,
					onCancelOAuth: handleCancelOAuth,
					onDisconnect: (engineId: string) => handleDeleteField(engineId),
					onCopyText
				}
			: {
					engine,
					credentialInputs,
					savingFieldKey,
					deletingFieldKey,
					inputClass,
					primaryBtnClass,
					secondaryBtnClass,
					onInputChange,
					onSaveField: handleSaveField,
					onSaveAllFields: handleSaveAllFields,
					onDeleteField: handleDeleteField
				};
</script>

<div
	data-scope={isAdminScope ? 'admin' : 'user'}
	class="flex flex-col gap-2.5 rounded-xl border border-gray-100/70 bg-gray-50/40 p-3 dark:border-white/[0.06] dark:bg-white/[0.02]"
>
	<!-- En-tête moteur -->
	<div class="flex items-center justify-between gap-2">
		<button
			type="button"
			class="flex min-w-0 flex-1 flex-wrap items-center justify-between gap-2 text-left"
			aria-expanded={expanded}
			on:click={() => (expanded = !expanded)}
		>
			<div class="flex min-w-0 flex-wrap items-center gap-2">
				<span class="text-xs font-medium text-gray-900 dark:text-gray-100">
					{engine.label}
				</span>
				<span
					class="rounded bg-gray-200/70 px-1.5 py-0.5 font-mono text-[10px] text-gray-700 dark:bg-white/10 dark:text-gray-300"
				>
					{engine.engine_id}
				</span>
				{#each engine.roles as role}
					<span
						class="rounded bg-blue-500/10 px-1.5 py-0.5 text-[10px] font-medium text-blue-600 dark:text-blue-400"
					>
						{formatRole(role)}
					</span>
				{/each}
				{#if modeLabel}
					<span
						class="rounded-full bg-indigo-500/10 px-1.5 py-0.5 text-[10px] font-medium text-indigo-700 dark:text-indigo-300"
					>
						{modeLabel}
					</span>
				{/if}
				{#if isDerivedInstance}
					<span
						class="rounded-full bg-amber-500/10 px-1.5 py-0.5 text-[10px] font-medium text-amber-700 dark:text-amber-300"
					>
						{$i18n.t('echo.llm_auth.instance_badge', { index: engine.instance_index ?? 2 })}
					</span>
				{/if}
				{#if isMultiInstanceCapable && !isDerivedInstance}
					<span
						class="rounded-full bg-gray-200/80 px-1.5 py-0.5 text-[10px] font-medium tabular-nums text-gray-600 dark:bg-white/10 dark:text-gray-300"
						title={$i18n.t('echo.llm_auth.instances_count_tooltip', {
							count: activeInstancesCount,
							max: maxInstances
						})}
					>
						{activeInstancesCount}/{maxInstances}
					</span>
				{/if}
			</div>

			<div class="flex shrink-0 items-center gap-2">
				{#if engine.auth_schema === null}
					<span
						class="inline-flex items-center gap-1 rounded-full bg-emerald-500/10 px-2 py-0.5 text-[11px] font-medium text-emerald-700 dark:text-emerald-400"
					>
						{$i18n.t('echo.llm_auth.no_auth_required')}
					</span>
				{:else if engine.auth_schema.mode === 'pkce_ssh' || engine.auth_schema.mode === 'oauth2_pkce'}
					<span
						class="inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-medium {isConnected
							? 'bg-emerald-500/10 text-emerald-700 dark:text-emerald-400'
							: 'bg-gray-200/70 text-gray-600 dark:bg-white/[0.06] dark:text-gray-400'}"
					>
						<span class="size-1.5 rounded-full {isConnected ? 'bg-emerald-500' : 'bg-gray-400'}"></span>
						{isConnected
							? $i18n.t('echo.llm_auth.oauth_active')
							: $i18n.t('echo.llm_auth.oauth_inactive')}
					</span>
				{:else}
					<span
						class="inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-medium {isConnected
							? 'bg-emerald-500/10 text-emerald-700 dark:text-emerald-400'
							: 'bg-gray-200/70 text-gray-600 dark:bg-white/[0.06] dark:text-gray-400'}"
					>
						<span class="size-1.5 rounded-full {isConnected ? 'bg-emerald-500' : 'bg-gray-400'}"></span>
						{isConnected
							? $i18n.t('echo.llm_auth.auth_configured')
							: $i18n.t('echo.llm_auth.auth_not_configured')}
					</span>
				{/if}
				<span class="text-xs text-gray-400 dark:text-gray-500" aria-hidden="true">
					{expanded ? '▴' : '▾'}
				</span>
			</div>
		</button>

		{#if canAddInstance || canRenameInstance || canDeleteInstance}
			<div class="flex shrink-0 items-center gap-1">
				{#if canAddInstance}
					<button
						type="button"
						class="inline-flex size-6 items-center justify-center rounded-md border border-gray-200/80 bg-white text-xs font-medium text-gray-700 transition hover:bg-gray-100 disabled:opacity-50 dark:border-white/[0.08] dark:bg-white/[0.03] dark:text-gray-200 dark:hover:bg-white/[0.08]"
						title={$i18n.t('echo.llm_auth.add_instance_button')}
						aria-label={$i18n.t('echo.llm_auth.add_instance_button')}
						disabled={instanceBusy}
						on:click={() => onCreateInstance?.(engine.base_engine_id || engine.engine_id)}
					>
						+
					</button>
				{/if}
				{#if canRenameInstance}
					<button
						type="button"
						class="inline-flex size-6 items-center justify-center rounded-md border border-gray-200/80 bg-white text-gray-600 transition hover:bg-gray-100 disabled:opacity-50 dark:border-white/[0.08] dark:bg-white/[0.03] dark:text-gray-300 dark:hover:bg-white/[0.08]"
						title={$i18n.t('echo.llm_auth.rename_instance_button')}
						aria-label={$i18n.t('echo.llm_auth.rename_instance_button')}
						disabled={instanceBusy}
						on:click={startRename}
					>
						<svg
							class="size-3"
							viewBox="0 0 24 24"
							fill="none"
							stroke="currentColor"
							stroke-width="2"
							stroke-linecap="round"
							stroke-linejoin="round"
							aria-hidden="true"
						>
							<path d="M12 20h9" />
							<path d="M16.5 3.5a2.121 2.121 0 1 1 3 3L7 19l-4 1 1-4Z" />
						</svg>
					</button>
				{/if}
				{#if canDeleteInstance}
					<button
						type="button"
						class="inline-flex size-6 items-center justify-center rounded-md border border-red-200/80 bg-red-50/70 text-red-600 transition hover:bg-red-100 disabled:opacity-50 dark:border-red-500/20 dark:bg-red-500/10 dark:text-red-400 dark:hover:bg-red-500/20"
						title={$i18n.t('echo.llm_auth.delete_instance_button')}
						aria-label={$i18n.t('echo.llm_auth.delete_instance_button')}
						disabled={instanceBusy}
						on:click={() => onDeleteInstance?.(engine)}
					>
						<svg
							class="size-3"
							viewBox="0 0 24 24"
							fill="none"
							stroke="currentColor"
							stroke-width="2"
							stroke-linecap="round"
							stroke-linejoin="round"
							aria-hidden="true"
						>
							<path d="M3 6h18" />
							<path d="M8 6V4h8v2" />
							<path d="M19 6l-1 14H6L5 6" />
							<path d="M10 11v6" />
							<path d="M14 11v6" />
						</svg>
					</button>
				{/if}
			</div>
		{/if}

		<slot name="header-actions" />
	</div>

	{#if editingName && canRenameInstance}
		<div
			class="flex flex-col gap-1 rounded-lg border border-gray-200/70 bg-white/70 p-2 dark:border-white/[0.06] dark:bg-black/20"
		>
			<div class="flex items-center gap-2">
				<input
					type="text"
					maxlength="48"
					class={inputClass}
					bind:value={draftDisplayName}
					placeholder={$i18n.t('echo.llm_auth.instance_name_placeholder')}
					disabled={instanceBusy}
					on:keydown={(e) => {
						if (e.key === 'Enter') {
							e.preventDefault();
							void submitRename();
						} else if (e.key === 'Escape') {
							e.preventDefault();
							editingName = false;
						}
					}}
				/>
				<button
					type="button"
					class={primaryBtnClass}
					disabled={instanceBusy}
					on:click={() => void submitRename()}
				>
					{$i18n.t('Save')}
				</button>
				<button
					type="button"
					class={secondaryBtnClass}
					on:click={() => (editingName = false)}
				>
					{$i18n.t('Cancel')}
				</button>
			</div>
			<p class="text-[10px] text-gray-500 dark:text-gray-400">
				{$i18n.t('echo.llm_auth.instance_name_reset_hint')}
			</p>
		</div>
	{/if}

	{#if expanded}
		<!-- Authentification selon auth_schema -->
		{#if authComponent}
			<svelte:component this={authComponent} {...authProps} />
		{/if}

		<!-- Options scopées moteur (scope === 'engine') -->
		{#if hasEngineScopedOptions && onChangeEngineOptions}
			<div class="border-t border-gray-200/60 pt-2 dark:border-white/[0.06]">
				<SchemaOptionsForm
					options={rawOptions}
					scope="engine"
					values={engineOptions}
					{inputClass}
					idPrefix={`engine-opt-${engine.engine_id}`}
					onChange={(key, value) =>
						onChangeEngineOptions?.(engine.engine_id, {
							...engineOptions,
							[key]: value
						})}
				/>
			</div>
		{/if}

		<!-- Sous-bloc Quotas / Consommation -->
		<EngineQuotaPanel {engine} {fallbackSnapshot} {isConnected} />
	{/if}
</div>
