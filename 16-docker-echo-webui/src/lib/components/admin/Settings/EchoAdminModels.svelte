<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 6.68.27.1 -->
<script lang="ts">
	import { getContext, onDestroy, onMount } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as i18nType } from 'i18next';
	import { toast } from 'svelte-sonner';

	import { getEchoToken } from '$lib/apis/echo';
	import {
		cancelAdminEngineOauth,
		createAdminEngineInstance,
		deleteAdminEngineCredentials,
		deleteAdminEngineInstance,
		discoverAdminEngineModels,
		getAdminModelsConfig,
		putAdminEngineCredentials,
		renameAdminEngineInstance,
		saveAdminModelsConfig,
		startAdminEngineOauth,
		type AdminModelsResponse,
		type DiscoveredModel,
		type LogicalModelMeta,
		type PantheonMode,
		type PantheonSlotConfig
	} from '$lib/apis/echo/models_admin';
	import type {
		EnginePublicSpec,
		EngineStatusItem,
		LlmQuotaSnapshot,
		PkceFlowState
	} from '$lib/apis/echo/llm_auth';
	import { invalidateEchoLlmCatalog, refreshEchoLlmCatalog } from '$lib/stores/echo';
	import { copyToClipboard } from '$lib/utils';
	import EchoConfirmDialog from '$lib/components/echo/ui/EchoConfirmDialog.svelte';
	import EchoSwitch from '$lib/components/echo/ui/EchoSwitch.svelte';
	import EchoSpinner from '$lib/components/echo/ui/EchoSpinner.svelte';

	import EchoSettingSection from '$lib/components/echo/ui/EchoSettingSection.svelte';
	import EngineCard from '$lib/components/chat/Settings/llm_auth/EngineCard.svelte';
	import PantheonBindingsTable from '$lib/components/chat/Settings/llm_auth/PantheonBindingsTable.svelte';

	export let saveHandler: () => void = () => {};

	const i18n: Writable<i18nType> = getContext('i18n');

	const inputClass =
		'h-7 w-full rounded-lg border border-gray-200/70 bg-white px-2 text-xs text-gray-900 outline-none transition focus:border-blue-500 dark:border-white/[0.08] dark:bg-black/30 dark:text-gray-100';
	const primaryBtnClass =
		'flex h-7 shrink-0 items-center justify-center gap-1.5 rounded-lg bg-gray-900 px-2.5 text-xs font-normal text-white transition hover:bg-black disabled:opacity-60 dark:bg-gray-100 dark:text-gray-900 dark:hover:bg-white';
	const secondaryBtnClass =
		'flex h-7 shrink-0 items-center justify-center gap-1.5 rounded-lg border border-gray-200 bg-white px-2.5 text-xs font-normal text-gray-700 transition hover:bg-gray-50 disabled:opacity-60 dark:border-white/[0.08] dark:bg-white/[0.03] dark:text-gray-300 dark:hover:bg-white/[0.06]';

	const EMPTY_SNAPSHOT: LlmQuotaSnapshot = {
		auth_sources: [],
		user_email: null,
		user_tier: null,
		project_id: null,
		tenant_id: '',
		credits_val: '0',
		quota_fraction: 0,
		quota_reset: '',
		quota_type: '',
		quota_model: '',
		quota_rpd_rem: '',
		quota_rpd_lim: '',
		quota_rpm_rem: '',
		quota_rpm_lim: '',
		quota_5h_fraction: null,
		quota_5h_reset: '',
		quota_5h_disabled: false,
		quota_weekly_fraction: null,
		quota_weekly_reset: ''
	};

	let loading = true;
	let saving = false;
	let loadError = '';
	let data: AdminModelsResponse | null = null;

	let enabledEngines: string[] = [];
	let governanceMode: PantheonMode = 'per_user';
	let engineOptionsDraft: Record<string, Record<string, any>> = {};
	let pantheonDraft: Record<string, PantheonSlotConfig> = {};
	let engineSwitchNonce: Record<string, number> = {};

	let credentialInputs: Record<string, string> = {};
	let savingFieldKey: string | null = null;
	let deletingFieldKey: string | null = null;
	let startingOAuthEngine: string | null = null;
	let cancellingOAuthEngine: string | null = null;
	let instanceBusyEngine: string | null = null;
	let pendingDeleteInstance: EngineStatusItem | null = null;
	let showDeleteInstanceConfirm = false;

	let localExpiresIn = 0;
	let pollTimer: ReturnType<typeof setInterval> | null = null;
	let countdownTimer: ReturnType<typeof setInterval> | null = null;
	let wasFlowActive = false;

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
				void loadConfig(true);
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

	const findActivePkceFlow = (res: AdminModelsResponse): PkceFlowState | null => {
		if (res.pkce_flow?.active) return res.pkce_flow;
		for (const eng of res.engines ?? []) {
			if (eng.auth?.pkce_flow?.active) return eng.auth.pkce_flow;
		}
		return null;
	};

	const getEnginePkceFlow = (
		res: AdminModelsResponse,
		engine: EnginePublicSpec & Partial<EngineStatusItem>
	): PkceFlowState | null => {
		const engineFlow = engine.auth?.pkce_flow;
		if (engineFlow?.active) return engineFlow;
		const globalFlow = res.pkce_flow;
		if (globalFlow?.active && (!globalFlow.engine_id || globalFlow.engine_id === engine.engine_id)) {
			return globalFlow;
		}
		return null;
	};

	const asEngineStatusItem = (
		eng: EnginePublicSpec & Partial<EngineStatusItem>
	): EngineStatusItem => ({
		...eng,
		auth: eng.auth ?? { configured: false, auth_required: eng.auth_schema !== null },
		quota: eng.quota ?? null
	});

	const applyResponse = (res: AdminModelsResponse, syncDraft = true) => {
		data = res;
		if (syncDraft) {
			enabledEngines = [...(res.config?.enabled_engines ?? [])];
			engineOptionsDraft = cloneData(res.config?.engine_options ?? {});
			pantheonDraft = cloneData(res.config?.pantheon ?? {});
			const rawMode = res.config?.governance_mode;
			if (rawMode === 'forced' || rawMode === 'per_user') {
				governanceMode = rawMode;
			} else {
				const anyForced = Object.values(res.config?.pantheon ?? {}).some(
					(slot) => slot?.mode === 'forced'
				);
				governanceMode = anyForced ? 'forced' : 'per_user';
			}
		}

		const activeFlow = findActivePkceFlow(res);
		if (activeFlow) {
			localExpiresIn = activeFlow.expires_in_sec;
			wasFlowActive = true;
			startPolling();
		} else if (wasFlowActive) {
			wasFlowActive = false;
			stopPolling();
			const lastResult =
				res.pkce_flow?.last_result ??
				(res.engines ?? []).map((e) => e.auth?.pkce_flow?.last_result).find((r) => Boolean(r));
			if (lastResult) {
				if (lastResult.success) toast.success(lastResult.message);
				else toast.error(lastResult.message);
			}
		} else {
			stopPolling();
		}
	};

	const loadConfig = async (silent = false) => {
		if (!silent) {
			loading = true;
			loadError = '';
		}
		try {
			const token = getEchoToken();
			const res = await getAdminModelsConfig(token);
			applyResponse(res, !silent);
		} catch (err: any) {
			if (!silent) {
				loadError = err?.message || $i18n.t('echo.admin_models.load_error');
			}
		} finally {
			if (!silent) loading = false;
		}
	};

	onMount(() => {
		void loadConfig(false);
	});

	onDestroy(() => {
		stopPolling();
	});

	$: engines = (data?.engines ?? [])
		.map(asEngineStatusItem)
		.sort((a, b) => (a.label || a.engine_id).localeCompare(b.label || b.engine_id));
	$: logicalModels = (data?.logical_models ?? []).map(
		(m): LogicalModelMeta => ({
			...m,
			label: m.label || m.key,
			optional: Boolean(m.optional),
			recommended_min_context: m.recommended_min_context ?? null
		})
	);
	$: enginesForTable = engines.map((eng) => ({
		...eng,
		enabled: enabledEngines.includes(eng.base_engine_id || eng.engine_id)
	}));
	$: hasAnyAdminConfiguredAuth = engines.some(
		(eng) =>
			eng.auth_schema !== null && Boolean(eng.auth?.configured || eng.auth?.oauth_connected)
	);

	const setGovernanceMode = (nextMode: PantheonMode) => {
		governanceMode = nextMode;
		const nextPantheon: Record<string, PantheonSlotConfig> = {};
		for (const [key, slot] of Object.entries(pantheonDraft)) {
			nextPantheon[key] = { ...slot, mode: nextMode };
		}
		pantheonDraft = nextPantheon;
	};

	const toggleEngine = (engine: EngineStatusItem, nextEnabled: boolean) => {
		if (engine.is_instance) return;
		if (!nextEnabled && engine.roles.includes('chat')) {
			const remainingChatEngines = engines.filter(
				(e) =>
					!e.is_instance &&
					e.engine_id !== engine.engine_id &&
					enabledEngines.includes(e.engine_id) &&
					e.roles.includes('chat')
			);
			if (remainingChatEngines.length === 0) {
				toast.warning($i18n.t('echo.admin_models.min_one_chat_engine'));
				engineSwitchNonce = {
					...engineSwitchNonce,
					[engine.engine_id]: (engineSwitchNonce[engine.engine_id] ?? 0) + 1
				};
				return;
			}
		}

		if (nextEnabled) {
			if (!enabledEngines.includes(engine.engine_id)) {
				enabledEngines = [...enabledEngines, engine.engine_id];
			}
		} else {
			const remainingEnabledIds = enabledEngines.filter((id) => id !== engine.engine_id);
			enabledEngines = remainingEnabledIds;

			// Nettoie ou rebascule les slots Panthéon pointant sur le moteur désactivé.
			let pantheonChanged = false;
			const nextPantheon: Record<string, PantheonSlotConfig> = { ...pantheonDraft };
			for (const [slotKey, slotCfg] of Object.entries(pantheonDraft)) {
				const slotBaseId =
					engines.find((e) => e.engine_id === slotCfg?.engine_id)?.base_engine_id ||
					slotCfg?.engine_id;
				if (slotBaseId !== engine.engine_id) continue;
				pantheonChanged = true;
				const slotMeta = logicalModels.find((m) => m.key === slotKey);
				if (!slotMeta || slotMeta.optional) {
					nextPantheon[slotKey] = {
						...slotCfg,
						mode: governanceMode,
						engine_id: '',
						model_id: '',
						params: {}
					};
				} else {
					const fallbackEngine = engines.find((e) => {
						const baseId = e.base_engine_id || e.engine_id;
						return (
							baseId !== engine.engine_id &&
							remainingEnabledIds.includes(baseId) &&
							(e.roles ?? []).includes(slotMeta.role)
						);
					});
					if (fallbackEngine) {
						let fallbackModelId = fallbackEngine.default_role_models?.[slotKey] ?? '';
						if (!fallbackModelId && fallbackEngine.model_selection_mode === 'static') {
							const compatStatic = Object.values(fallbackEngine.models ?? {}).filter(
								(m) => m.enabled !== false && (m.roles ?? []).includes(slotMeta.role)
							);
							fallbackModelId = compatStatic[0]?.id ?? '';
						}
						nextPantheon[slotKey] = {
							mode: governanceMode,
							engine_id: fallbackEngine.engine_id,
							model_id: fallbackModelId,
							params: {}
						};
					} else {
						nextPantheon[slotKey] = {
							...slotCfg,
							mode: governanceMode,
							engine_id: '',
							model_id: '',
							params: {}
						};
					}
				}
			}
			if (pantheonChanged) {
				pantheonDraft = nextPantheon;
			}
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

	const handleSaveAdminCredentials = async (engineId: string, payload: any) => {
		const keys = Object.keys(payload?.credentials ?? {});
		const inputKey = keys.length > 1 ? `${engineId}:__all__` : `${engineId}:${keys[0] ?? ''}`;
		savingFieldKey = inputKey;
		try {
			await putAdminEngineCredentials(getEchoToken(), engineId, payload);
			if (keys.length > 0) {
				const nextInputs = { ...credentialInputs };
				for (const key of keys) {
					nextInputs[`${engineId}:${key}`] = '';
				}
				credentialInputs = nextInputs;
			}
			await loadConfig(true);
			toast.success($i18n.t('echo.llm_auth.credentials_saved'));
		} catch (err: any) {
			toast.error(err?.message || `${err}`);
		} finally {
			savingFieldKey = null;
		}
	};

	const handleDeleteAdminCredentials = async (engineId: string, fieldKey?: string) => {
		const inputKey = `${engineId}:${fieldKey ?? '__all__'}`;
		deletingFieldKey = inputKey;
		try {
			await deleteAdminEngineCredentials(
				getEchoToken(),
				engineId,
				fieldKey ? { field_key: fieldKey } : undefined
			);
			await loadConfig(true);
			toast.success($i18n.t('echo.llm_auth.credentials_deleted'));
		} catch (err: any) {
			toast.error(err?.message || `${err}`);
		} finally {
			deletingFieldKey = null;
		}
	};

	const handleStartAdminOAuth = async (engineId: string) => {
		startingOAuthEngine = engineId;
		try {
			const res = await startAdminEngineOauth(getEchoToken(), engineId);
			if (data) {
				data = {
					...data,
					pkce_flow: { ...res.pkce_flow, engine_id: res.pkce_flow.engine_id || engineId }
				};
			}
			localExpiresIn = res.pkce_flow.expires_in_sec;
			wasFlowActive = true;
			startPolling();
		} catch (err: any) {
			toast.error(err?.message || `${err}`);
		} finally {
			startingOAuthEngine = null;
		}
	};

	const handleCancelAdminOAuth = async (engineId: string) => {
		cancellingOAuthEngine = engineId;
		try {
			await cancelAdminEngineOauth(getEchoToken(), engineId);
			wasFlowActive = false;
			stopPolling();
			await loadConfig(true);
			toast.info($i18n.t('echo.llm_auth.oauth_cancelled'));
		} catch (err: any) {
			toast.error(err?.message || `${err}`);
		} finally {
			cancellingOAuthEngine = null;
		}
	};

	const handleCreateAdminInstance = async (baseEngineId: string) => {
		instanceBusyEngine = baseEngineId;
		try {
			const res = await createAdminEngineInstance(getEchoToken(), baseEngineId);
			await loadConfig(true);
			invalidateEchoLlmCatalog();
			void refreshEchoLlmCatalog({ force: true });
			toast.success($i18n.t('echo.llm_auth.instance_created', { engine: res.engine_id }));
		} catch (err: any) {
			toast.error(err?.message || `${err}`);
		} finally {
			instanceBusyEngine = null;
		}
	};

	const handleRenameAdminInstance = async (engineId: string, displayName: string) => {
		instanceBusyEngine = engineId;
		try {
			await renameAdminEngineInstance(getEchoToken(), engineId, displayName);
			await loadConfig(true);
			invalidateEchoLlmCatalog();
			void refreshEchoLlmCatalog({ force: true });
			toast.success($i18n.t('echo.llm_auth.instance_renamed'));
		} catch (err: any) {
			toast.error(err?.message || `${err}`);
			throw err;
		} finally {
			instanceBusyEngine = null;
		}
	};

	const handleRequestDeleteAdminInstance = (engine: EngineStatusItem) => {
		pendingDeleteInstance = engine;
		showDeleteInstanceConfirm = true;
	};

	const handleConfirmDeleteAdminInstance = async () => {
		const target = pendingDeleteInstance;
		if (!target) return;
		pendingDeleteInstance = null;
		instanceBusyEngine = target.engine_id;
		try {
			await deleteAdminEngineInstance(getEchoToken(), target.engine_id);
			if (target.engine_id in engineOptionsDraft) {
				const nextOpts = { ...engineOptionsDraft };
				delete nextOpts[target.engine_id];
				engineOptionsDraft = nextOpts;
			}
			let nextPantheon = pantheonDraft;
			let pantheonChanged = false;
			for (const [slotKey, slotCfg] of Object.entries(pantheonDraft)) {
				if (slotCfg?.engine_id === target.engine_id) {
					if (!pantheonChanged) {
						nextPantheon = { ...pantheonDraft };
						pantheonChanged = true;
					}
					nextPantheon[slotKey] = {
						...slotCfg,
						mode: governanceMode,
						engine_id: '',
						model_id: '',
						params: {}
					};
				}
			}
			if (pantheonChanged) {
				pantheonDraft = nextPantheon;
			}
			await loadConfig(true);
			invalidateEchoLlmCatalog();
			void refreshEchoLlmCatalog({ force: true });
			toast.success($i18n.t('echo.llm_auth.instance_deleted', { engine: target.engine_id }));
		} catch (err: any) {
			toast.error(err?.message || `${err}`);
		} finally {
			instanceBusyEngine = null;
		}
	};

	const handleDiscoverAdminModels = async (
		engineId: string,
		role: string
	): Promise<DiscoveredModel[]> => {
		try {
			const res = await discoverAdminEngineModels(getEchoToken(), engineId, role);
			return Array.isArray(res?.models) ? res.models : [];
		} catch (err: any) {
			toast.error(err?.message || `${err}`);
			return [];
		}
	};

	const handleSave = async () => {
		if (saving) return;
		saving = true;
		try {
			const token = getEchoToken();
			const normalizedPantheon: Record<string, PantheonSlotConfig> = {};
			for (const [key, slot] of Object.entries(pantheonDraft)) {
				normalizedPantheon[key] = { ...slot, mode: governanceMode };
			}
			const res = await saveAdminModelsConfig(token, {
				version: 2,
				governance_mode: governanceMode,
				enabled_engines: enabledEngines,
				engine_options: engineOptionsDraft,
				pantheon: normalizedPantheon
			});
			applyResponse(res, true);
			invalidateEchoLlmCatalog();
			void refreshEchoLlmCatalog({ force: true });
			toast.success($i18n.t('echo.admin_models.save_success'));
			saveHandler();
		} catch (err: any) {
			toast.error(err?.message || $i18n.t('echo.admin_models.save_error'));
		} finally {
			saving = false;
		}
	};
</script>

<form
	class="flex h-full flex-col justify-between text-sm"
	novalidate
	on:submit|preventDefault={handleSave}
>
	<div class="h-full overflow-y-scroll pr-1 scrollbar-hidden">
		{#if loading}
			<div class="flex h-full min-h-40 items-center justify-center">
				<EchoSpinner />
			</div>
		{:else if loadError}
			<div
				class="flex items-center justify-between gap-3 rounded-xl border border-red-200 bg-red-50/60 p-4 text-xs text-red-700 dark:border-red-900/50 dark:bg-red-950/20 dark:text-red-300"
			>
				<span>{loadError}</span>
				<button
					type="button"
					class="rounded-lg bg-red-600 px-3 py-1 text-white transition hover:bg-red-700"
					on:click={() => loadConfig(false)}
				>
					{$i18n.t('echo.admin_models.retry')}
				</button>
			</div>
		{:else if data}
			<!-- Bloc 1 : Moteurs & Connexions centrales administrateur (_admin) -->
			<EchoSettingSection
				first={true}
				title={$i18n.t('echo.admin_models.engines_section_title')}
			>
				<div class="flex flex-col gap-3">
					{#each engines as engine (engine.engine_id)}
						{@const isEnabled = enabledEngines.includes(engine.base_engine_id || engine.engine_id)}
						<EngineCard
							{engine}
							fallbackSnapshot={EMPTY_SNAPSHOT}
							pkceFlow={getEnginePkceFlow(data, engine)}
							{localExpiresIn}
							{credentialInputs}
							{savingFieldKey}
							{deletingFieldKey}
							{startingOAuthEngine}
							{cancellingOAuthEngine}
							{inputClass}
							{primaryBtnClass}
							{secondaryBtnClass}
							isAdminScope={true}
							canManageInstances={governanceMode === 'forced' || Boolean(engine.is_instance)}
							instanceBusy={instanceBusyEngine === engine.engine_id ||
								instanceBusyEngine === (engine.base_engine_id || engine.engine_id)}
							onCreateInstance={governanceMode === 'forced' && isEnabled
								? handleCreateAdminInstance
								: undefined}
							onRenameInstance={governanceMode === 'forced'
								? handleRenameAdminInstance
								: undefined}
							onDeleteInstance={handleRequestDeleteAdminInstance}
							engineOptions={engineOptionsDraft[engine.engine_id] ?? {}}
							onChangeEngineOptions={(engineId, nextOpts) => {
								engineOptionsDraft = {
									...engineOptionsDraft,
									[engineId]: nextOpts
								};
							}}
							onInputChange={(key, val) => {
								credentialInputs = { ...credentialInputs, [key]: val };
							}}
							onSaveCredentials={handleSaveAdminCredentials}
							onDeleteCredentials={handleDeleteAdminCredentials}
							onStartOAuth={handleStartAdminOAuth}
							onCancelOAuth={handleCancelAdminOAuth}
							onCopyText={copyText}
						>
							<div slot="header-actions" class="flex shrink-0 items-center gap-2">
								<span class="text-[11px] font-medium text-gray-600 dark:text-gray-300">
									{isEnabled ? $i18n.t('Enabled') : $i18n.t('Disabled')}
								</span>
								{#if !engine.is_instance}
									{#key engineSwitchNonce[engine.engine_id] ?? 0}
										<EchoSwitch
											state={isEnabled}
											tooltip={true}
											ariaLabel={engine.label}
											on:change={(e) => toggleEngine(engine, Boolean(e.detail))}
										/>
									{/key}
								{/if}
							</div>
						</EngineCard>
					{/each}
				</div>
			</EchoSettingSection>

			<!-- Bloc 2 : Table de gouvernance Panthéon -->
			<EchoSettingSection title={$i18n.t('echo.admin_models.pantheon_governance_title')}>
				<div class="flex flex-col gap-3">
					<div class="flex flex-col gap-2">
						<div class="text-xs font-medium text-gray-800 dark:text-gray-200">
							{$i18n.t('echo.admin_models.governance_mode_label')}
						</div>
						<div
							class="grid grid-cols-1 gap-2 sm:grid-cols-2"
							role="radiogroup"
							aria-label={$i18n.t('echo.admin_models.governance_mode_label')}
						>
							<button
								type="button"
								role="radio"
								aria-checked={governanceMode === 'per_user'}
								class="flex flex-col items-start gap-0.5 rounded-xl border px-3 py-2 text-left transition {governanceMode ===
								'per_user'
									? 'border-blue-500/60 bg-blue-500/10 text-gray-900 dark:border-blue-400/60 dark:bg-blue-500/15 dark:text-white'
									: 'border-gray-200/70 bg-white/60 text-gray-700 hover:bg-gray-50 dark:border-white/[0.08] dark:bg-white/[0.02] dark:text-gray-300 dark:hover:bg-white/[0.05]'}"
								on:click={() => setGovernanceMode('per_user')}
							>
								<span class="text-xs font-medium">{$i18n.t('echo.pantheon.mode_per_user')}</span>
								<span class="text-[11px] text-gray-500 dark:text-gray-400">
									{$i18n.t('echo.admin_models.governance_per_user_desc')}
								</span>
							</button>
							<button
								type="button"
								role="radio"
								aria-checked={governanceMode === 'forced'}
								class="flex flex-col items-start gap-0.5 rounded-xl border px-3 py-2 text-left transition {governanceMode ===
								'forced'
									? 'border-indigo-500/60 bg-indigo-500/10 text-gray-900 dark:border-indigo-400/60 dark:bg-indigo-500/15 dark:text-white'
									: 'border-gray-200/70 bg-white/60 text-gray-700 hover:bg-gray-50 dark:border-white/[0.08] dark:bg-white/[0.02] dark:text-gray-300 dark:hover:bg-white/[0.05]'}"
								on:click={() => setGovernanceMode('forced')}
							>
								<span class="text-xs font-medium">{$i18n.t('echo.pantheon.mode_forced')}</span>
								<span class="text-[11px] text-gray-500 dark:text-gray-400">
									{$i18n.t('echo.admin_models.governance_forced_desc')}
								</span>
							</button>
						</div>

						{#if governanceMode === 'per_user' && hasAnyAdminConfiguredAuth}
							<div
								class="rounded-lg border border-blue-200/70 bg-blue-50/60 px-2.5 py-1.5 text-[11px] text-blue-800 dark:border-blue-500/20 dark:bg-blue-500/10 dark:text-blue-200"
							>
								{$i18n.t('echo.admin_models.per_user_global_creds_info')}
							</div>
						{/if}
					</div>

					<PantheonBindingsTable
						scope="admin"
						{governanceMode}
						engines={enginesForTable}
						{logicalModels}
						pantheonAdmin={pantheonDraft}
						userBindings={{}}
						effectiveBindings={{}}
						onDiscoverModels={handleDiscoverAdminModels}
						onUpdateAdminSlot={(key, next) => {
							pantheonDraft = {
								...pantheonDraft,
								[key]: { ...next, mode: governanceMode }
							};
						}}
					/>
				</div>
			</EchoSettingSection>
		{/if}
	</div>

	<div class="flex justify-end pt-3 text-sm font-medium">
		<button
			class="rounded-full bg-black px-3.5 py-1.5 text-sm font-medium text-white transition hover:bg-gray-900 disabled:opacity-50 dark:bg-white dark:text-black dark:hover:bg-gray-100"
			type="submit"
			disabled={loading || saving || Boolean(loadError)}
		>
			{#if saving}
				<span class="inline-flex items-center gap-1.5">
					<EchoSpinner className="size-3.5" />
					<span>{$i18n.t('Save')}</span>
				</span>
			{:else}
				{$i18n.t('Save')}
			{/if}
		</button>
	</div>
</form>

<EchoConfirmDialog
	bind:show={showDeleteInstanceConfirm}
	title={$i18n.t('echo.llm_auth.delete_instance_confirm_title')}
	message={$i18n.t('echo.llm_auth.delete_instance_confirm_message', {
		label: pendingDeleteInstance?.label ?? '',
		engine: pendingDeleteInstance?.engine_id ?? ''
	})}
	confirmLabel={$i18n.t('Delete')}
	on:confirm={handleConfirmDeleteAdminInstance}
/>
