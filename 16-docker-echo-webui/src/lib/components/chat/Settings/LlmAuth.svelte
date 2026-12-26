<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 6.68.27.1 -->
<script lang="ts">
	import { onDestroy, onMount, getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as i18nType } from 'i18next';
	import { toast } from 'svelte-sonner';

	import { getEchoToken, getEchoWmChatSnapshot } from '$lib/apis/echo';
	import {
		cancelEngineOAuthFlow,
		createUserEngineInstance,
		deleteEngineCredentials,
		deleteUserEngineInstance,
		discoverUserEngineModels,
		getLlmAuthStatus,
		renameUserEngineInstance,
		resetLlmAuth,
		saveEngineCredentials,
		saveUserBindings,
		startEngineOAuthFlow,
		type EngineStatusItem,
		type LlmAuthStatusResponse,
		type PkceFlowState
	} from '$lib/apis/echo/llm_auth';
	import type {
		DiscoveredModel,
		LogicalModelMeta,
		PantheonMode,
		PantheonSlotConfig
	} from '$lib/apis/echo/models_admin';
	import { chatId } from '$lib/stores';
	import { copyToClipboard } from '$lib/utils';
	import {
		bumpEchoLlmCatalogVersion,
		echoContextGauge,
		echoEffectiveBindings,
		echoLlmCatalog,
		refreshEchoLlmCatalog
	} from '$lib/stores/echo';
	import EchoConfirmDialog from '$lib/components/echo/ui/EchoConfirmDialog.svelte';
	import EchoSpinner from '$lib/components/echo/ui/EchoSpinner.svelte';

	import EngineCard from './llm_auth/EngineCard.svelte';
	import PantheonBindingsTable from './llm_auth/PantheonBindingsTable.svelte';
	import EchoSettingRow from '$lib/components/echo/ui/EchoSettingRow.svelte';
	import EchoSettingSection from '$lib/components/echo/ui/EchoSettingSection.svelte';

	const i18n: Writable<i18nType> = getContext('i18n');

	let loading = true;
	let refreshing = false;
	let startingOAuthEngine: string | null = null;
	let cancellingOAuthEngine: string | null = null;
	let savingFieldKey: string | null = null;
	let deletingFieldKey: string | null = null;
	let savingBindings = false;
	let resetting = false;
	let showResetConfirm = false;
	let instanceBusyEngine: string | null = null;
	let pendingDeleteInstance: EngineStatusItem | null = null;
	let showDeleteInstanceConfirm = false;

	// Saisies de credentials indexées par `${engine_id}:${field.key}`
	let credentialInputs: Record<string, string> = {};

	// Brouillon des options moteur et surcharges Panthéon utilisateur
	let bindingsDirty = false;
	let userEngineOptions: Record<string, Record<string, any>> = {};
	let userBindingsDraft: Record<string, Partial<PantheonSlotConfig> & { tech_model_id?: string; options?: Record<string, any> }> = {};
	let pendingOverrides: Record<string, PantheonSlotConfig | null> = {};

	let statusData: LlmAuthStatusResponse | null = null;
	let localExpiresIn = 0;

	let pollTimer: ReturnType<typeof setInterval> | null = null;
	let countdownTimer: ReturnType<typeof setInterval> | null = null;
	let wasFlowActive = false;

	const inputClass =
		'h-7 w-full rounded-lg border border-gray-100/50 bg-gray-50/40 px-2 text-xs text-gray-700 outline-hidden transition-colors placeholder:text-gray-400 focus:border-blue-400 dark:border-white/[0.04] dark:bg-white/[0.03] dark:text-gray-300 dark:placeholder:text-gray-500 dark:focus:border-blue-500';
	const primaryBtnClass =
		'flex h-7 shrink-0 items-center justify-center gap-1.5 rounded-lg bg-gray-900 px-2.5 text-xs font-normal text-white transition hover:bg-black disabled:opacity-60 dark:bg-gray-100 dark:text-gray-900 dark:hover:bg-white';
	const secondaryBtnClass =
		'flex h-7 shrink-0 items-center justify-center gap-1.5 rounded-lg border border-gray-200 bg-white px-2.5 text-xs font-normal text-gray-700 transition hover:bg-gray-50 disabled:opacity-60 dark:border-white/[0.08] dark:bg-white/[0.03] dark:text-gray-300 dark:hover:bg-white/[0.06]';
	const dangerBtnClass =
		'flex h-7 shrink-0 items-center justify-center gap-1.5 rounded-lg bg-red-600 px-2.5 text-xs font-normal text-white transition hover:bg-red-700 disabled:opacity-60 dark:bg-red-500/90 dark:hover:bg-red-500';

	const cloneData = <T,>(val: T): T => JSON.parse(JSON.stringify(val));

	const stopPolling = () => {
		if (pollTimer) {
			clearInterval(pollTimer);
			pollTimer = null;
		}
		if (countdownTimer) {
			clearInterval(countdownTimer);
			countdownTimer = null;
		}
	};

	const startPolling = () => {
		if (!pollTimer) {
			pollTimer = setInterval(() => {
				void fetchStatus(false, true);
			}, 2000);
		}
		if (!countdownTimer) {
			countdownTimer = setInterval(() => {
				if (localExpiresIn > 0) {
					localExpiresIn -= 1;
				}
			}, 1000);
		}
	};

	const copyText = async (text: string, successLabel: string) => {
		const copied = await copyToClipboard(text);
		if (copied) {
			toast.success(successLabel);
		} else {
			toast.error($i18n.t('echo.llm_auth.copy_failed'));
		}
	};

	const getEnginePkceFlow = (
		data: LlmAuthStatusResponse,
		engine: EngineStatusItem
	): PkceFlowState | null => {
		const engineFlow = engine.auth?.pkce_flow;
		if (engineFlow?.active) return engineFlow;
		const globalFlow = data.pkce_flow;
		if (globalFlow?.active && (!globalFlow.engine_id || globalFlow.engine_id === engine.engine_id)) {
			return globalFlow;
		}
		return null;
	};

	const findActivePkceFlow = (data: LlmAuthStatusResponse): PkceFlowState | null => {
		if (data.pkce_flow?.active) return data.pkce_flow;
		for (const engine of data.engines ?? []) {
			if (engine.auth?.pkce_flow?.active) {
				return engine.auth.pkce_flow;
			}
		}
		return null;
	};

	const syncDrafts = (data: LlmAuthStatusResponse) => {
		userEngineOptions = cloneData(data.user_engine_options ?? {});
		userBindingsDraft = cloneData(data.user_bindings ?? {});
		pendingOverrides = {};
		bindingsDirty = false;
	};

	const fetchStatus = async (refresh = false, silent = false, forceSyncDraft = false) => {
		if (refresh) refreshing = true;
		if (!silent && !statusData) loading = true;

		try {
			const cleanChatId = $chatId && $chatId !== '_new' ? $chatId : undefined;
			const next = await getLlmAuthStatus(getEchoToken(), refresh, cleanChatId);
			statusData = next;
			echoLlmCatalog.set(next);
			if (next?.effective_bindings) {
				echoEffectiveBindings.set(next.effective_bindings);
			}

			if (!bindingsDirty || forceSyncDraft) {
				syncDrafts(next);
			}

			const activeFlow = findActivePkceFlow(next);
			if (activeFlow) {
				localExpiresIn = activeFlow.expires_in_sec;
				wasFlowActive = true;
				startPolling();
			} else if (wasFlowActive) {
				wasFlowActive = false;
				stopPolling();
				const res =
					next.pkce_flow?.last_result ??
					(next.engines ?? []).map((e) => e.auth?.pkce_flow?.last_result).find((r) => Boolean(r));
				if (res) {
					if (res.success) {
						toast.success(res.message);
						bumpEchoLlmCatalogVersion();
						void refreshGaugeSnapshot();
					} else {
						toast.error(res.message);
					}
				}
			} else {
				stopPolling();
			}
		} catch (err) {
			if (!silent) {
				toast.error(`${err}`);
			}
		} finally {
			loading = false;
			refreshing = false;
		}
	};

	const handleStartEngineOAuth = async (engineId: string) => {
		startingOAuthEngine = engineId;
		try {
			const res = await startEngineOAuthFlow(getEchoToken(), engineId);
			if (statusData) {
				statusData = {
					...statusData,
					pkce_flow: { ...res.pkce_flow, engine_id: res.pkce_flow.engine_id || engineId }
				};
			} else {
				await fetchStatus(false, true);
			}
			localExpiresIn = res.pkce_flow.expires_in_sec;
			wasFlowActive = true;
			startPolling();
		} catch (err) {
			toast.error(`${err}`);
		} finally {
			startingOAuthEngine = null;
		}
	};

	const handleCancelEngineOAuth = async (engineId: string) => {
		cancellingOAuthEngine = engineId;
		try {
			await cancelEngineOAuthFlow(getEchoToken(), engineId);
			wasFlowActive = false;
			stopPolling();
			await fetchStatus(false, true);
			toast.info($i18n.t('echo.llm_auth.oauth_cancelled'));
		} catch (err) {
			toast.error(`${err}`);
		} finally {
			cancellingOAuthEngine = null;
		}
	};

	const handleSaveEngineCredentials = async (
		engineId: string,
		payload: { credentials: Record<string, string> }
	) => {
		const keys = Object.keys(payload?.credentials ?? {});
		const inputKey = keys.length > 1 ? `${engineId}:__all__` : `${engineId}:${keys[0] ?? ''}`;
		savingFieldKey = inputKey;
		try {
			await saveEngineCredentials(getEchoToken(), engineId, payload);
			if (keys.length > 0) {
				const nextInputs = { ...credentialInputs };
				for (const key of keys) {
					nextInputs[`${engineId}:${key}`] = '';
				}
				credentialInputs = nextInputs;
			}
			await fetchStatus(false, true);
			bumpEchoLlmCatalogVersion();
			void refreshGaugeSnapshot();
			toast.success($i18n.t('echo.llm_auth.credentials_saved'));
		} catch (err) {
			toast.error(`${err}`);
		} finally {
			savingFieldKey = null;
		}
	};

	const handleDeleteEngineCredential = async (engineId: string, fieldKey?: string) => {
		const inputKey = `${engineId}:${fieldKey ?? '__all__'}`;
		deletingFieldKey = inputKey;
		try {
			await deleteEngineCredentials(getEchoToken(), engineId, fieldKey);
			await fetchStatus(false, true);
			bumpEchoLlmCatalogVersion();
			void refreshGaugeSnapshot();
			toast.success($i18n.t('echo.llm_auth.credentials_deleted'));
		} catch (err) {
			toast.error(`${err}`);
		} finally {
			deletingFieldKey = null;
		}
	};

	const handleCreateUserInstance = async (baseEngineId: string) => {
		instanceBusyEngine = baseEngineId;
		try {
			const res = await createUserEngineInstance(getEchoToken(), baseEngineId);
			await fetchStatus(false, true);
			bumpEchoLlmCatalogVersion();
			void refreshGaugeSnapshot();
			toast.success($i18n.t('echo.llm_auth.instance_created', { engine: res.engine_id }));
		} catch (err: any) {
			toast.error(err?.message || `${err}`);
		} finally {
			instanceBusyEngine = null;
		}
	};

	const handleRenameUserInstance = async (engineId: string, displayName: string) => {
		instanceBusyEngine = engineId;
		try {
			await renameUserEngineInstance(getEchoToken(), engineId, displayName);
			await fetchStatus(false, true);
			bumpEchoLlmCatalogVersion();
			void refreshGaugeSnapshot();
			toast.success($i18n.t('echo.llm_auth.instance_renamed'));
		} catch (err: any) {
			toast.error(err?.message || `${err}`);
			throw err;
		} finally {
			instanceBusyEngine = null;
		}
	};

	const handleRequestDeleteUserInstance = (engine: EngineStatusItem) => {
		pendingDeleteInstance = engine;
		showDeleteInstanceConfirm = true;
	};

	const handleConfirmDeleteUserInstance = async () => {
		const target = pendingDeleteInstance;
		if (!target) return;
		pendingDeleteInstance = null;
		instanceBusyEngine = target.engine_id;
		try {
			await deleteUserEngineInstance(getEchoToken(), target.engine_id);
			if (target.engine_id in userEngineOptions) {
				const nextOpts = { ...userEngineOptions };
				delete nextOpts[target.engine_id];
				userEngineOptions = nextOpts;
			}
			let nextBindings = userBindingsDraft;
			let bindingsChanged = false;
			for (const [slotKey, slotCfg] of Object.entries(userBindingsDraft)) {
				if (slotCfg?.engine_id === target.engine_id) {
					if (!bindingsChanged) {
						nextBindings = { ...userBindingsDraft };
						bindingsChanged = true;
					}
					delete nextBindings[slotKey];
				}
			}
			if (bindingsChanged) {
				userBindingsDraft = nextBindings;
			}
			let nextPending = pendingOverrides;
			let pendingChanged = false;
			for (const [slotKey, slotCfg] of Object.entries(pendingOverrides)) {
				if (slotCfg?.engine_id === target.engine_id) {
					if (!pendingChanged) {
						nextPending = { ...pendingOverrides };
						pendingChanged = true;
					}
					delete nextPending[slotKey];
				}
			}
			if (pendingChanged) {
				pendingOverrides = nextPending;
			}
			await fetchStatus(false, true);
			await refreshGaugeSnapshot();
			toast.success($i18n.t('echo.llm_auth.instance_deleted', { engine: target.engine_id }));
		} catch (err: any) {
			toast.error(err?.message || `${err}`);
		} finally {
			instanceBusyEngine = null;
		}
	};

	const handleDiscoverUserModels = async (
		engineId: string,
		role: string
	): Promise<DiscoveredModel[]> => {
		try {
			const res = await discoverUserEngineModels(getEchoToken(), engineId, role);
			return Array.isArray(res?.models) ? res.models : [];
		} catch (err: any) {
			toast.error(err?.message || `${err}`);
			return [];
		}
	};

	const handleUpdateUserSlot = (key: string, next: PantheonSlotConfig | null) => {
		bindingsDirty = true;
		if (next === null) {
			const nextDraft = { ...userBindingsDraft };
			delete nextDraft[key];
			userBindingsDraft = nextDraft;
			pendingOverrides = { ...pendingOverrides, [key]: null };
			return;
		}
		userBindingsDraft = { ...userBindingsDraft, [key]: next };
		pendingOverrides = { ...pendingOverrides, [key]: next };
	};

	const refreshGaugeSnapshot = async () => {
		try {
			const snap = await getEchoWmChatSnapshot(getEchoToken(), $chatId || '_new', false);
			if (snap?.context_stats) {
				echoContextGauge.set(snap.context_stats);
			}
		} catch {
			// Ignorer les erreurs silencieuses de rafraîchissement de jauge
		}
	};

	const handleSaveBindings = async () => {
		if (!statusData || savingBindings) return;
		savingBindings = true;
		try {
			const cleanChatId = $chatId && $chatId !== '_new' ? $chatId : undefined;
			await saveUserBindings(getEchoToken(), {
				engine_options: userEngineOptions,
				pantheon_overrides: pendingOverrides,
				chat_id: cleanChatId
			});
			toast.success($i18n.t('echo.llm_auth.bindings_saved'));
			await refreshEchoLlmCatalog({ chatId: cleanChatId, force: true });
			await fetchStatus(false, true, true);
			await refreshGaugeSnapshot();
		} catch (err: any) {
			toast.error(err?.message || `${err}`);
		} finally {
			savingBindings = false;
		}
	};

	const handleResetAuth = async () => {
		resetting = true;
		try {
			wasFlowActive = false;
			stopPolling();
			await resetLlmAuth(getEchoToken());
			await refreshEchoLlmCatalog({ force: true });
			await fetchStatus(false, true, true);
			toast.success($i18n.t('echo.llm_auth.reset_success'));
		} catch (err) {
			toast.error(`${err}`);
		} finally {
			resetting = false;
		}
	};

	onMount(() => {
		void fetchStatus(false, false, true);
	});

	onDestroy(() => {
		stopPolling();
	});

	$: engines = [...(statusData?.engines ?? [])].sort((a, b) =>
		(a.label || a.engine_id).localeCompare(b.label || b.engine_id)
	);
	$: logicalModels = (statusData?.logical_models ?? []).map(
		(m): LogicalModelMeta => ({
			...m,
			label: m.label || m.key,
			optional: Boolean(m.optional),
			recommended_min_context: m.recommended_min_context ?? null
		})
	);
	$: governanceMode = (statusData?.governance_mode === 'forced'
		? 'forced'
		: 'per_user') as PantheonMode;
	$: pantheonAdmin = statusData?.pantheon_admin ?? {};
	$: effectiveBindings = statusData?.effective_bindings ?? {};
</script>

<div id="tab-llm-auth" class="flex h-full flex-col text-sm">
	<div class="flex items-center justify-between gap-2 pb-2">
		<h2 class="text-sm font-medium text-gray-900 dark:text-white">
			{$i18n.t('echo.llm_auth.title')}
		</h2>
		<button
			type="button"
			class={secondaryBtnClass}
			disabled={loading || refreshing}
			on:click={() => fetchStatus(true, false)}
		>
			{#if refreshing}
				<EchoSpinner className="size-3.5" />
			{/if}
			<span>{$i18n.t('Refresh')}</span>
		</button>
	</div>

	<div class="min-h-0 w-full flex-1 overflow-y-auto pr-1.5 scrollbar-hover">
		{#if loading && !statusData}
			<div class="flex h-40 items-center justify-center">
				<EchoSpinner className="size-5" />
			</div>
		{:else if statusData}
			{#if governanceMode === 'forced'}
				<div
					class="mb-3 rounded-xl border border-indigo-500/30 bg-indigo-500/10 px-3 py-2 text-xs text-indigo-800 dark:border-indigo-400/30 dark:bg-indigo-500/15 dark:text-indigo-200"
				>
					{$i18n.t('echo.llm_auth.forced_mode_banner')}
				</div>
			{:else}
				<!-- Bloc 1 : Connexions moteurs personnelles -->
				<EchoSettingSection first title={$i18n.t('echo.llm_auth.engines_section_title')}>
					<div class="flex flex-col gap-3">
						{#each engines as engine (engine.engine_id)}
							<EngineCard
								{engine}
								fallbackSnapshot={statusData.snapshot}
								pkceFlow={getEnginePkceFlow(statusData, engine)}
								{localExpiresIn}
								{credentialInputs}
								{savingFieldKey}
								{deletingFieldKey}
								{startingOAuthEngine}
								{cancellingOAuthEngine}
								{inputClass}
								{primaryBtnClass}
								{secondaryBtnClass}
								isAdminScope={false}
								canManageInstances={governanceMode === 'per_user'}
								instanceBusy={instanceBusyEngine === engine.engine_id ||
									instanceBusyEngine === (engine.base_engine_id || engine.engine_id)}
								onCreateInstance={handleCreateUserInstance}
								onRenameInstance={handleRenameUserInstance}
								onDeleteInstance={handleRequestDeleteUserInstance}
								engineOptions={userEngineOptions[engine.engine_id] ?? {}}
								onChangeEngineOptions={(engineId, nextOpts) => {
									userEngineOptions = {
										...userEngineOptions,
										[engineId]: nextOpts
									};
									bindingsDirty = true;
								}}
								onInputChange={(key, val) => {
									credentialInputs = { ...credentialInputs, [key]: val };
								}}
								onSaveCredentials={handleSaveEngineCredentials}
								onDeleteCredentials={handleDeleteEngineCredential}
								onStartOAuth={handleStartEngineOAuth}
								onCancelOAuth={handleCancelEngineOAuth}
								onCopyText={copyText}
							/>
						{/each}
					</div>
				</EchoSettingSection>
			{/if}

			<!-- Bloc 2 : Préférences Panthéon -->
			<EchoSettingSection
				first={governanceMode === 'forced'}
				title={$i18n.t('echo.llm_auth.bindings_section_title')}
			>
				<div class="flex flex-col gap-3">
					<PantheonBindingsTable
						scope="user"
						{governanceMode}
						{engines}
						{logicalModels}
						{pantheonAdmin}
						userBindings={userBindingsDraft}
						{effectiveBindings}
						onDiscoverModels={handleDiscoverUserModels}
						onUpdateUserSlot={handleUpdateUserSlot}
						disabled={savingBindings}
					/>

					{#if governanceMode !== 'forced'}
						<div class="flex items-center justify-end gap-2 pt-1">
							<button
								type="button"
								class={primaryBtnClass}
								disabled={savingBindings}
								on:click={handleSaveBindings}
							>
								{#if savingBindings}<EchoSpinner className="size-3.5" />{/if}
								<span>{$i18n.t('echo.llm_auth.save_bindings_button')}</span>
							</button>
						</div>
					{/if}
				</div>
			</EchoSettingSection>

			<!-- Section 3 : Zone sensible -->
			{#if governanceMode !== 'forced'}
				<EchoSettingSection title={$i18n.t('echo.llm_auth.danger_section_title')}>
					<EchoSettingRow
						label={$i18n.t('echo.llm_auth.reset_label')}
						description={$i18n.t('echo.llm_auth.reset_description')}
					>
						<button
							type="button"
							class={dangerBtnClass}
							disabled={resetting}
							on:click={() => {
								showResetConfirm = true;
							}}
						>
							{#if resetting}<EchoSpinner className="size-3.5" />{/if}
							<span>{$i18n.t('echo.llm_auth.reset_button')}</span>
						</button>
					</EchoSettingRow>
				</EchoSettingSection>
			{/if}
		{/if}
	</div>
</div>

<EchoConfirmDialog
	bind:show={showResetConfirm}
	title={$i18n.t('echo.llm_auth.reset_confirm_title')}
	message={$i18n.t('echo.llm_auth.reset_confirm_message')}
	confirmLabel={$i18n.t('Reset')}
	on:confirm={handleResetAuth}
/>

<EchoConfirmDialog
	bind:show={showDeleteInstanceConfirm}
	title={$i18n.t('echo.llm_auth.delete_instance_confirm_title')}
	message={$i18n.t('echo.llm_auth.delete_instance_confirm_message', {
		label: pendingDeleteInstance?.label ?? '',
		engine: pendingDeleteInstance?.engine_id ?? ''
	})}
	confirmLabel={$i18n.t('Delete')}
	on:confirm={handleConfirmDeleteUserInstance}
/>
