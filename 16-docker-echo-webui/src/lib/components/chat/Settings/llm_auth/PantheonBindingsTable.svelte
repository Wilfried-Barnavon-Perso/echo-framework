<!-- Copyright (c) 2025-2026 Wilfried BARNAVON -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- version: 6.69.15.1 -->
<!-- Historique: 6.69.15.1: Isolation héritage adminSlot.params par modèle, préservation thinking:null, reset thinking_level au changement de modèle et libellé Auto explicite. | 6.64.1.1: Helpers getInheritedModelId()/getFreeformSuggestions(), filtrage is_template et placeholders i18n par défaut/hérité. -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as i18nType } from 'i18next';

	import type {
		EffectiveBindingV2,
		EnginePublicSpec,
		EngineStatusItem
	} from '$lib/apis/echo/llm_auth';
	import type {
		DiscoveredModel,
		EngineOptionSpec,
		LogicalModelMeta,
		PantheonMode,
		PantheonSlotConfig
	} from '$lib/apis/echo/models_admin';
	import EchoSpinner from '$lib/components/echo/ui/EchoSpinner.svelte';

	import SchemaOptionsForm from './SchemaOptionsForm.svelte';

	const i18n: Writable<i18nType> = getContext('i18n');

	type UserSlotInput = Partial<PantheonSlotConfig> & {
		tech_model_id?: string;
		options?: Record<string, any>;
	};

	export let scope: 'admin' | 'user';
	export let governanceMode: PantheonMode = 'per_user';
	export let engines: (EnginePublicSpec & Partial<EngineStatusItem>)[] = [];
	export let logicalModels: LogicalModelMeta[] = [];
	export let pantheonAdmin: Record<string, PantheonSlotConfig> = {};
	export let userBindings: Record<string, UserSlotInput> = {};
	export let effectiveBindings: Record<string, EffectiveBindingV2> = {};
	export let onDiscoverModels: (engineId: string, role: string) => Promise<DiscoveredModel[]>;
	export let onUpdateAdminSlot: ((key: string, next: PantheonSlotConfig) => void) | undefined =
		undefined;
	export let onUpdateUserSlot:
		| ((key: string, next: PantheonSlotConfig | null) => void)
		| undefined = undefined;
	export let disabled = false;

	const inputClass =
		'h-7 w-full rounded-lg border border-gray-200/70 bg-white px-2 text-xs text-gray-900 outline-none transition focus:border-blue-500 disabled:cursor-not-allowed disabled:opacity-60 dark:border-white/[0.08] dark:bg-black/30 dark:text-gray-100';
	const smallBtnClass =
		'inline-flex h-7 items-center gap-1 whitespace-nowrap rounded-lg border border-gray-200/70 bg-white px-2 text-[11px] font-medium text-gray-700 transition hover:bg-gray-100 disabled:cursor-not-allowed disabled:opacity-50 dark:border-white/[0.08] dark:bg-white/[0.04] dark:text-gray-200 dark:hover:bg-white/[0.08]';

	let expandedSlots: Record<string, boolean> = {};
	let discoveredCache: Record<string, DiscoveredModel[]> = {};
	let discoveringKeys: Record<string, boolean> = {};
	const autoDiscoveredKeys = new Set<string>();

	const translateWithFallback = (t: i18nType['t'], key: string, fallback: string): string => {
		const tr = t(key);
		return tr && tr !== key ? tr : fallback;
	};

	const formatRole = (t: i18nType['t'], role: string): string =>
		translateWithFallback(t, `echo.engines.roles.${role.trim().toLowerCase()}`, role);

	const formatThinkingLevel = (t: i18nType['t'], lvl: string): string =>
		translateWithFallback(t, `echo.engines.thinking_levels.${lvl.trim().toLowerCase()}`, lvl);

	const formatServiceTier = (t: i18nType['t'], tier: string): string =>
		translateWithFallback(t, `echo.engines.service_tiers.${tier.trim().toLowerCase()}`, tier);

	const formatModality = (t: i18nType['t'], mod: string): string =>
		translateWithFallback(t, `echo.engines.modalities.${mod.trim().toLowerCase()}`, mod);

	const formatTokenCount = (n?: number | null): string => {
		if (n === null || n === undefined || !Number.isFinite(n)) return '';
		if (n >= 1_000_000) return `${Math.round((n / 1_000_000) * 10) / 10}M`;
		if (n >= 100_000) return `${Math.floor(n / 1000)}k`;
		if (n >= 1000) return `${Math.floor((n / 1000) * 10) / 10}k`;
		return String(n);
	};

	const getSlotDisplayName = (slot: LogicalModelMeta, t: i18nType['t']): string => {
		if (slot.label_i18n) {
			const direct = t(slot.label_i18n);
			if (direct && direct !== slot.label_i18n) return direct;
		}
		const i18nKey = `echo.cognition.${slot.key.toLowerCase()}`;
		const translated = t(i18nKey);
		return translated && translated !== i18nKey ? translated : slot.label || slot.key;
	};

	$: chatSlots = (logicalModels ?? [])
		.filter((m) => m.conversational_pyramid || m.role === 'chat')
		.sort((a, b) => (a.hierarchy ?? 99) - (b.hierarchy ?? 99));
	$: specializedSlots = (logicalModels ?? [])
		.filter((m) => !m.conversational_pyramid && m.role !== 'chat')
		.sort((a, b) =>
			getSlotDisplayName(a, $i18n.t).localeCompare(getSlotDisplayName(b, $i18n.t))
		);

	// Toutes les fonctions appelées depuis le template reçoivent leurs dépendances en arguments
	// explicites (Svelte 5 legacy encapsule les `{@const}` et expressions dans `$.untrack`).
	const getCompatibleEngines = (
		role: string,
		enginesList: (EnginePublicSpec & Partial<EngineStatusItem>)[]
	) =>
		(enginesList ?? [])
			.filter((eng) => (eng.roles ?? []).includes(role) && eng.enabled !== false)
			.sort((a, b) => (a.label || a.engine_id).localeCompare(b.label || b.engine_id));

	const findEngine = (
		engineId: string,
		enginesList: (EnginePublicSpec & Partial<EngineStatusItem>)[]
	) => (enginesList ?? []).find((eng) => eng.engine_id === engineId) ?? null;

	const isSlotLockedForUser = (
		currentScope: 'admin' | 'user',
		currentGovernanceMode: PantheonMode
	): boolean => currentScope === 'user' && currentGovernanceMode === 'forced';

	const hasUserOverride = (
		slotKey: string,
		currentUserBindings: Record<string, UserSlotInput>
	): boolean =>
		Boolean(
			currentUserBindings && Object.prototype.hasOwnProperty.call(currentUserBindings, slotKey)
		);

	const getInheritedModelId = (
		slotKey: string,
		currentScope: 'admin' | 'user',
		engine: (EnginePublicSpec & Partial<EngineStatusItem>) | null,
		adminSlot: PantheonSlotConfig | undefined
	): string => {
		if (!engine) return '';
		if (currentScope === 'admin') {
			return String(engine.default_role_models?.[slotKey] ?? '');
		}
		const adminSameEngine = String(adminSlot?.engine_id ?? '') === engine.engine_id;
		return String(
			(adminSameEngine ? adminSlot?.model_id : '') || engine.default_role_models?.[slotKey] || ''
		);
	};

	const getSlotConfig = (
		slotKey: string,
		currentScope: 'admin' | 'user',
		currentGovernanceMode: PantheonMode,
		currentPantheonAdmin: Record<string, PantheonSlotConfig>,
		currentUserBindings: Record<string, UserSlotInput>,
		currentEffectiveBindings: Record<string, EffectiveBindingV2>,
		enginesList: (EnginePublicSpec & Partial<EngineStatusItem>)[]
	): PantheonSlotConfig => {
		const adminSlot = currentPantheonAdmin?.[slotKey];
		if (currentScope === 'admin') {
			return {
				mode: currentGovernanceMode,
				engine_id: String(adminSlot?.engine_id ?? ''),
				model_id: String(adminSlot?.model_id ?? ''),
				params: { ...(adminSlot?.params ?? {}) }
			};
		}

		const locked = currentGovernanceMode === 'forced';
		const userOverride = !locked ? currentUserBindings?.[slotKey] : undefined;
		const eff = currentEffectiveBindings?.[slotKey];
		const effectiveEngineId = String(
			userOverride?.engine_id ?? adminSlot?.engine_id ?? eff?.engine_id ?? ''
		);
		const effectiveEngineObj = findEngine(effectiveEngineId, enginesList);
		const inheritAdminParams =
			Boolean(effectiveEngineId) && effectiveEngineId === String(adminSlot?.engine_id ?? '');

		// En mode dynamic_freeform non verrouillé, ne jamais pré-remplir model_id depuis
		// l'admin ni default_role_models afin d'éviter de figer une surcharge involontaire
		// lors de la modification d'une option (ex: thinking_level).
		let effectiveModelId = '';
		if (locked) {
			effectiveModelId = String(
				adminSlot?.model_id ||
					eff?.model_id ||
					eff?.tech_model_id ||
					effectiveEngineObj?.default_role_models?.[slotKey] ||
					''
			);
		} else if (effectiveEngineObj?.model_selection_mode === 'dynamic_freeform') {
			effectiveModelId = String(userOverride?.model_id ?? userOverride?.tech_model_id ?? '');
		} else {
			effectiveModelId = String(
				userOverride?.model_id ??
					userOverride?.tech_model_id ??
					(inheritAdminParams ? adminSlot?.model_id : undefined) ??
					eff?.model_id ??
					eff?.tech_model_id ??
					''
			);
		}

		const adminModelId = String(adminSlot?.model_id ?? '');
		const userExplicitModelId = String(
			userOverride?.model_id ?? userOverride?.tech_model_id ?? ''
		).trim();
		const hasDistinctUserModel =
			Boolean(userExplicitModelId) && userExplicitModelId !== adminModelId;
		const inheritedAdminParams: Record<string, any> = {};
		if (inheritAdminParams && adminSlot?.params) {
			for (const [k, v] of Object.entries(adminSlot.params)) {
				if (
					hasDistinctUserModel &&
					(k === 'thinking_level' || k === 'context_window' || k === 'max_output_tokens')
				) {
					continue;
				}
				inheritedAdminParams[k] = v;
			}
		}

		return {
			mode: currentGovernanceMode,
			engine_id: effectiveEngineId,
			model_id: effectiveModelId,
			params: {
				...inheritedAdminParams,
				...(userOverride?.params ?? userOverride?.options ?? {})
			}
		};
	};

	const getStaticModelsForRole = (
		engine: (EnginePublicSpec & Partial<EngineStatusItem>) | null,
		role: string
	) => {
		if (!engine?.models) return [];
		return Object.values(engine.models).filter(
			(m) => m.enabled !== false && m.is_template !== true && (m.roles ?? []).includes(role)
		);
	};

	const getDynamicModels = (
		engineId: string,
		role: string,
		cache: Record<string, DiscoveredModel[]>
	): DiscoveredModel[] => {
		const cacheKey = `${engineId}:${role}`;
		return cache[cacheKey] ?? [];
	};

	const getFreeformSuggestions = (
		engine: (EnginePublicSpec & Partial<EngineStatusItem>) | null,
		role: string,
		cache: Record<string, DiscoveredModel[]>
	): DiscoveredModel[] => {
		if (!engine) return [];
		const byId = new Map<string, DiscoveredModel>();
		// Priorité aux modèles découverts en live (qui portent max_input_tokens/max_output_tokens)
		for (const dm of getDynamicModels(engine.engine_id, role, cache)) {
			if (dm?.id) byId.set(dm.id, dm);
		}
		for (const sm of getStaticModelsForRole(engine, role)) {
			if (sm?.id && !byId.has(sm.id)) {
				byId.set(sm.id, {
					id: sm.id,
					label: sm.label,
					roles: sm.roles,
					max_input_tokens: sm.max_input_tokens,
					max_output_tokens: sm.max_output_tokens,
					modalities: sm.modalities
				});
			}
		}
		return Array.from(byId.values());
	};

	const getSelectedModelMeta = (
		engine: (EnginePublicSpec & Partial<EngineStatusItem>) | null,
		modelId: string,
		role: string,
		cache: Record<string, DiscoveredModel[]>
	): Record<string, any> | null => {
		if (!engine || !modelId) return null;
		const staticMeta = engine.models?.[modelId];
		if (staticMeta && !staticMeta.is_template) return staticMeta as Record<string, any>;
		const engineModels = Object.values(engine.models ?? {});
		const templateMeta =
			(engineModels.find(
				(m: any) => m?.is_template === true && Array.isArray(m?.roles) && m.roles.includes(role)
			) as Record<string, any> | undefined) ??
			(engineModels.find(
				(m: any) => Array.isArray(m?.roles) && m.roles.includes(role)
			) as Record<string, any> | undefined) ??
			null;
		const dynMeta =
			getDynamicModels(engine.engine_id, role, cache).find((m) => m.id === modelId) ?? null;
		if (dynMeta && templateMeta) {
			return {
				...templateMeta,
				...dynMeta,
				thinking: 'thinking' in dynMeta ? dynMeta.thinking : templateMeta.thinking,
				max_input_tokens: dynMeta.max_input_tokens ?? templateMeta.max_input_tokens,
				max_output_tokens: dynMeta.max_output_tokens ?? templateMeta.max_output_tokens,
				modalities: dynMeta.modalities ?? templateMeta.modalities
			};
		}
		if (dynMeta) return dynMeta;
		if (engine.model_selection_mode === 'dynamic_freeform' && templateMeta) return templateMeta;
		return null;
	};

	const getThinkingLevels = (
		modelMeta: Record<string, any> | null
	): string[] => {
		if (!modelMeta) return [];
		const direct = modelMeta.thinking_levels ?? modelMeta.allowed_thinking_levels;
		if (Array.isArray(direct) && direct.length > 0) return direct.map(String);
		const supported = modelMeta.thinking?.supported_levels;
		if (Array.isArray(supported) && supported.length > 0) return supported.map(String);
		return [];
	};

	const getServiceTiers = (
		engine: (EnginePublicSpec & Partial<EngineStatusItem>) | null,
		modelMeta: Record<string, any> | null
	): string[] => {
		const fromModel = modelMeta?.service_tiers ?? modelMeta?.allowed_service_tiers;
		if (Array.isArray(fromModel) && fromModel.length > 0) return fromModel.map(String);
		const fromEngine = engine?.service_tiers?.tiers;
		if (Array.isArray(fromEngine) && fromEngine.length > 0) return fromEngine.map(String);
		return [];
	};

	const getModelOptions = (
		engine: (EnginePublicSpec & Partial<EngineStatusItem>) | null
	): EngineOptionSpec[] => {
		if (!engine) return [];
		return engine.options ?? engine.custom_options ?? [];
	};

	const isEngineAuthReady = (
		engine: (EnginePublicSpec & Partial<EngineStatusItem>) | null
	): boolean =>
		Boolean(
			engine &&
				(engine.auth_schema === null || engine.auth?.configured || engine.auth?.oauth_connected)
		);

	const isAdminAuthMissing = (
		engine: (EnginePublicSpec & Partial<EngineStatusItem>) | null
	): boolean => {
		if (!engine || engine.auth_schema === null) return false;
		return !isEngineAuthReady(engine);
	};

	const hasForcedMissingAdminAuth = (
		currentScope: 'admin' | 'user',
		currentGovernanceMode: PantheonMode,
		engine: (EnginePublicSpec & Partial<EngineStatusItem>) | null
	): boolean => {
		if (currentScope !== 'admin' || currentGovernanceMode !== 'forced' || !engine) return false;
		return isAdminAuthMissing(engine);
	};

	const emitUpdate = (slotKey: string, next: PantheonSlotConfig) => {
		if (scope === 'admin') {
			onUpdateAdminSlot?.(slotKey, next);
		} else {
			onUpdateUserSlot?.(slotKey, next);
		}
	};

	const handleEngineChange = (slot: LogicalModelMeta, newEngineId: string) => {
		const current = getSlotConfig(
			slot.key,
			scope,
			governanceMode,
			pantheonAdmin,
			userBindings,
			effectiveBindings,
			engines
		);
		const nextEngine = findEngine(newEngineId, engines);
		let nextModelId = '';
		if (nextEngine && nextEngine.model_selection_mode !== 'dynamic_freeform') {
			const defaultSlotModel = nextEngine.default_role_models?.[slot.key];
			if (defaultSlotModel) {
				nextModelId = defaultSlotModel;
			} else if (nextEngine.model_selection_mode === 'static') {
				const compat = getStaticModelsForRole(nextEngine, slot.role);
				nextModelId = compat[0]?.id ?? '';
			}
		}
		emitUpdate(slot.key, {
			mode: current.mode,
			engine_id: newEngineId,
			model_id: nextModelId,
			params: {}
		});
		if (nextEngine?.model_selection_mode === 'dynamic_freeform' && isEngineAuthReady(nextEngine)) {
			void handleRefreshModels(newEngineId, slot.role);
		}
	};

	const handleModelChange = (slotKey: string, role: string, newModelId: string) => {
		const current = getSlotConfig(
			slotKey,
			scope,
			governanceMode,
			pantheonAdmin,
			userBindings,
			effectiveBindings,
			engines
		);
		const nextEngine = findEngine(current.engine_id, engines);
		const inheritedModelId = getInheritedModelId(
			slotKey,
			scope,
			nextEngine,
			pantheonAdmin?.[slotKey]
		);
		const nextMeta = getSelectedModelMeta(
			nextEngine,
			newModelId || inheritedModelId,
			role,
			discoveredCache
		);
		const nextLevels = getThinkingLevels(nextMeta);
		const nextParams: Record<string, any> = { ...(current.params ?? {}) };
		const modelChanged = String(newModelId ?? '') !== String(current.model_id ?? '');
		if (
			modelChanged ||
			(nextParams.thinking_level !== undefined &&
				nextParams.thinking_level !== '' &&
				(nextLevels.length === 0 || !nextLevels.includes(String(nextParams.thinking_level))))
		) {
			delete nextParams.thinking_level;
		}
		emitUpdate(slotKey, {
			...current,
			model_id: newModelId,
			params: nextParams
		});
	};

	const handleParamChange = (slotKey: string, paramKey: string, value: any) => {
		const current = getSlotConfig(
			slotKey,
			scope,
			governanceMode,
			pantheonAdmin,
			userBindings,
			effectiveBindings,
			engines
		);
		emitUpdate(slotKey, {
			...current,
			params: {
				...current.params,
				[paramKey]: value
			}
		});
	};

	const handleRefreshModels = async (engineId: string, role: string) => {
		if (!engineId || !onDiscoverModels) return;
		const cacheKey = `${engineId}:${role}`;
		discoveringKeys = { ...discoveringKeys, [cacheKey]: true };
		try {
			const list = await onDiscoverModels(engineId, role);
			discoveredCache = { ...discoveredCache, [cacheKey]: Array.isArray(list) ? list : [] };
		} finally {
			discoveringKeys = { ...discoveringKeys, [cacheKey]: false };
		}
	};

	const toggleExpanded = (slotKey: string) => {
		expandedSlots = { ...expandedSlots, [slotKey]: !expandedSlots[slotKey] };
	};

	$: {
		for (const slot of logicalModels ?? []) {
			const cfg = getSlotConfig(
				slot.key,
				scope,
				governanceMode,
				pantheonAdmin,
				userBindings,
				effectiveBindings,
				engines
			);
			const eng = findEngine(cfg.engine_id, engines);
			if (eng && eng.model_selection_mode === 'dynamic_freeform' && isEngineAuthReady(eng)) {
				const key = `${eng.engine_id}:${slot.role}`;
				if (!autoDiscoveredKeys.has(key)) {
					autoDiscoveredKeys.add(key);
					void handleRefreshModels(eng.engine_id, slot.role);
				}
			}
		}
	}
</script>

<div class="flex flex-col gap-4">
	{#each [{ titleKey: 'echo.pantheon.section_chat', slots: chatSlots }, { titleKey: 'echo.pantheon.section_specialized', slots: specializedSlots }] as section (section.titleKey)}
		{#if section.slots.length > 0}
			<div class="flex flex-col gap-2">
				<div class="text-[11px] font-semibold uppercase tracking-wide text-gray-500 dark:text-gray-400">
					{$i18n.t(section.titleKey)}
				</div>

				<div class="flex flex-col gap-2">
					{#each section.slots as slot (slot.key)}
						{@const cfg = getSlotConfig(slot.key, scope, governanceMode, pantheonAdmin, userBindings, effectiveBindings, engines)}
						{@const compatEngines = getCompatibleEngines(slot.role, engines)}
						{@const selectedEngine = findEngine(cfg.engine_id, engines)}
						{@const inheritedModelId = getInheritedModelId(slot.key, scope, selectedEngine, pantheonAdmin?.[slot.key])}
						{@const effectiveModelId = cfg.model_id || inheritedModelId}
						{@const hasEngineInCompat = !cfg.engine_id || compatEngines.some((eng) => eng.engine_id === cfg.engine_id)}
						{@const isLocked = isSlotLockedForUser(scope, governanceMode)}
						{@const isRowDisabled = disabled || isLocked}
						{@const modelMeta = getSelectedModelMeta(selectedEngine, effectiveModelId, slot.role, discoveredCache)}
						{@const modelOptions = getModelOptions(selectedEngine).filter(
							(o) => (o.scope ?? 'engine') === 'model' && (!o.roles || o.roles.length === 0 || o.roles.includes(slot.role))
						)}
						{@const thinkingLevels = getThinkingLevels(modelMeta)}
						{@const serviceTiers = getServiceTiers(selectedEngine, modelMeta)}
						{@const hasModelMetaBadges = Boolean(
							modelMeta &&
								(modelMeta.max_input_tokens ||
									modelMeta.max_output_tokens ||
									(Array.isArray(modelMeta.modalities) && modelMeta.modalities.length > 0) ||
									(modelMeta.pricing &&
										(modelMeta.pricing.input_per_1m_usd != null ||
											modelMeta.pricing.output_per_1m_usd != null)))
						)}
						{@const canExpand = Boolean(selectedEngine && (modelOptions.length > 0 || thinkingLevels.length > 0 || serviceTiers.length > 0 || hasModelMetaBadges))}
						{@const isExpanded = Boolean(expandedSlots[slot.key])}
						{@const cacheKey = `${cfg.engine_id}:${slot.role}`}
						{@const isDiscovering = Boolean(discoveringKeys[cacheKey])}
						{@const eff = effectiveBindings?.[slot.key]}
						{@const needsUserAuth = scope === 'user' && !isLocked && Boolean(eff?.requires_user_auth && !eff?.configured)}
						{@const forcedMissingAuth = hasForcedMissingAdminAuth(scope, governanceMode, selectedEngine)}

						<div
							class="flex flex-col gap-2 rounded-xl border border-gray-200/70 bg-gray-50/50 p-2.5 dark:border-white/[0.06] dark:bg-white/[0.02]"
						>
							<div class="grid grid-cols-1 items-center gap-2 {scope === 'user' ? 'md:grid-cols-[minmax(140px,1.1fr)_minmax(150px,1.2fr)_minmax(180px,1.5fr)_196px]' : 'md:grid-cols-[minmax(140px,1.1fr)_minmax(150px,1.2fr)_minmax(180px,1.5fr)_112px]'}">
								<!-- Colonne Slot -->
								<div class="flex flex-col gap-0.5 min-w-0">
									<div class="flex flex-wrap items-center gap-1.5">
										<span class="text-xs font-medium text-gray-900 dark:text-gray-100">
											{getSlotDisplayName(slot, $i18n.t)}
										</span>
										<span
											class="rounded bg-blue-500/10 px-1.5 py-0.5 text-[10px] font-medium text-blue-600 dark:text-blue-400"
										>
											{formatRole($i18n.t, slot.role)}
										</span>
									</div>
									<div class="flex flex-wrap items-center gap-1.5 text-[10px] text-gray-400">
										<span class="font-mono">{slot.key}</span>
										{#if isLocked}
											<span
												class="rounded-full bg-indigo-500/10 px-1.5 py-0.5 font-medium text-indigo-700 dark:text-indigo-300"
											>
												{$i18n.t('echo.pantheon.managed_by_admin')}
											</span>
										{/if}
										{#if needsUserAuth}
											<span
												class="rounded-full bg-amber-500/10 px-1.5 py-0.5 font-medium text-amber-700 dark:text-amber-300"
											>
												{$i18n.t('echo.pantheon.user_auth_required')}
											</span>
										{/if}
									</div>
								</div>

								<!-- Colonne Moteur -->
								<div>
									<select
										class={inputClass}
										value={cfg.engine_id}
										disabled={isRowDisabled}
										on:change={(e) => handleEngineChange(slot, e.currentTarget.value)}
									>
										{#if slot.optional}
											<option value="">{$i18n.t('echo.pantheon.none_disabled')}</option>
										{:else if !cfg.engine_id}
											<option value="">{$i18n.t('echo.pantheon.select_engine')}</option>
										{/if}
										{#if !hasEngineInCompat}
											<option value={cfg.engine_id} disabled>
												{selectedEngine ? selectedEngine.label : cfg.engine_id} ({$i18n.t('Disabled')})
											</option>
										{/if}
										{#each compatEngines as eng (eng.engine_id)}
											<option value={eng.engine_id}>
												{eng.label}{scope === 'admin' &&
												governanceMode === 'forced' &&
												isAdminAuthMissing(eng)
													? ` — (${$i18n.t('echo.pantheon.admin_auth_missing_short')})`
													: ''}
											</option>
										{/each}
									</select>
								</div>

								<!-- Colonne Modèle -->
								<div class="flex items-center gap-1.5">
									{#if !selectedEngine}
										<input
											type="text"
											class={inputClass}
											value=""
											disabled
											placeholder={$i18n.t('echo.pantheon.no_engine_selected')}
										/>
									{:else if selectedEngine.model_selection_mode === 'dynamic_freeform'}
										{@const listId = `pantheon-models-${scope}-${slot.key}`}
										{@const freeformSuggestions = getFreeformSuggestions(selectedEngine, slot.role, discoveredCache)}
										<input
											type="text"
											list={listId}
											class={inputClass}
											value={cfg.model_id}
											disabled={isRowDisabled}
											placeholder={!isRowDisabled && inheritedModelId
												? scope === 'admin'
													? $i18n.t('echo.pantheon.model_default_placeholder', { model: inheritedModelId })
													: $i18n.t('echo.pantheon.model_inherited_placeholder', { model: inheritedModelId })
												: $i18n.t('echo.pantheon.model_placeholder')}
											on:input={(e) => handleModelChange(slot.key, slot.role, e.currentTarget.value)}
										/>
										<datalist id={listId}>
											{#each freeformSuggestions as dm (dm.id)}
												<option value={dm.id}>{dm.label || dm.id}</option>
											{/each}
										</datalist>
										<button
											type="button"
											class={smallBtnClass}
											disabled={isRowDisabled || isDiscovering}
											title={$i18n.t('echo.pantheon.refresh_models')}
											on:click={() => handleRefreshModels(selectedEngine.engine_id, slot.role)}
										>
											{#if isDiscovering}
												<EchoSpinner className="size-3.5" />
											{:else}
												<span>↻</span>
											{/if}
										</button>
									{:else}
										<select
											class={inputClass}
											value={cfg.model_id}
											disabled={isRowDisabled}
											on:change={(e) => handleModelChange(slot.key, slot.role, e.currentTarget.value)}
										>
											{#if !cfg.model_id}
												<option value="">{$i18n.t('echo.pantheon.select_model')}</option>
											{/if}
											{#each getStaticModelsForRole(selectedEngine, slot.role) as m (m.id)}
												<option value={m.id}>{m.label || m.id}</option>
											{/each}
										</select>
									{/if}
								</div>

								<!-- Colonne Actions / Gouvernance -->
								<div class="flex flex-nowrap items-center justify-end gap-1.5">
									{#if scope === 'user' && !isLocked && hasUserOverride(slot.key, userBindings)}
										<button
											type="button"
											class={smallBtnClass}
											disabled={disabled}
											on:click={() => onUpdateUserSlot?.(slot.key, null)}
										>
											{$i18n.t('echo.pantheon.reset_to_default')}
										</button>
									{/if}

									{#if canExpand}
										<button
											type="button"
											class={smallBtnClass}
											on:click={() => toggleExpanded(slot.key)}
										>
											{$i18n.t('echo.pantheon.params')}
											<span>{isExpanded ? '▴' : '▾'}</span>
										</button>
									{/if}
								</div>
							</div>

							{#if forcedMissingAuth}
								<div
									class="rounded-md border border-amber-500/30 bg-amber-500/10 px-2.5 py-1 text-[11px] text-amber-700 dark:text-amber-300"
								>
									{$i18n.t('echo.pantheon.forced_missing_admin_auth')}
								</div>
							{/if}

							{#if isExpanded && selectedEngine}
								<div
									class="flex flex-col gap-2.5 rounded-lg border border-gray-200/60 bg-white/60 p-2.5 dark:border-white/[0.06] dark:bg-black/20"
								>
									{#if hasModelMetaBadges && modelMeta}
										<div class="flex flex-wrap items-center gap-1.5 text-[10px]">
											{#if modelMeta.max_input_tokens}
												<span
													class="rounded bg-gray-200/70 px-1.5 py-0.5 text-gray-700 dark:bg-white/10 dark:text-gray-300"
												>
													{$i18n.t('echo.pantheon.meta_context', {
														value: formatTokenCount(modelMeta.max_input_tokens)
													})}
												</span>
											{/if}
											{#if modelMeta.max_output_tokens}
												<span
													class="rounded bg-gray-200/70 px-1.5 py-0.5 text-gray-700 dark:bg-white/10 dark:text-gray-300"
												>
													{$i18n.t('echo.pantheon.meta_max_output', {
														value: formatTokenCount(modelMeta.max_output_tokens)
													})}
												</span>
											{/if}
											{#if Array.isArray(modelMeta.modalities) && modelMeta.modalities.length > 0}
												<span
													class="rounded bg-gray-200/70 px-1.5 py-0.5 text-gray-700 dark:bg-white/10 dark:text-gray-300"
												>
													{$i18n.t('echo.pantheon.meta_modalities', {
														value: modelMeta.modalities.map((m) => formatModality($i18n.t, String(m))).join(', ')
													})}
												</span>
											{/if}
											{#if modelMeta.pricing && (modelMeta.pricing.input_per_1m_usd != null || modelMeta.pricing.output_per_1m_usd != null)}
												<span
													class="rounded bg-gray-200/70 px-1.5 py-0.5 text-gray-700 dark:bg-white/10 dark:text-gray-300"
												>
													{$i18n.t('echo.pantheon.meta_pricing', {
														input: Number(modelMeta.pricing.input_per_1m_usd ?? 0).toFixed(2),
														output: Number(modelMeta.pricing.output_per_1m_usd ?? 0).toFixed(2)
													})}
												</span>
											{/if}
										</div>
									{/if}

									<SchemaOptionsForm
										options={modelOptions}
										scope="model"
										values={cfg.params}
										disabled={isRowDisabled}
										slotRole={slot.role}
										isChatRole={slot.role === 'chat'}
										recommendedMinContext={slot.recommended_min_context ?? 32768}
										idPrefix={`pantheon-${scope}-${slot.key}`}
										onChange={(k, v) => handleParamChange(slot.key, k, v)}
									/>

									{#if thinkingLevels.length > 0 || serviceTiers.length > 0}
										<div class="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
											{#if thinkingLevels.length > 0}
												<div class="flex flex-col gap-1">
													<label
														for={`pantheon-${scope}-${slot.key}-thinking_level`}
														class="text-[11px] font-medium text-gray-700 dark:text-gray-300"
													>
														{$i18n.t('echo.pantheon.thinking_level')}
													</label>
													<select
														id={`pantheon-${scope}-${slot.key}-thinking_level`}
														class={inputClass}
														value={String(cfg.params?.thinking_level ?? '')}
														disabled={isRowDisabled}
														on:change={(e) =>
															handleParamChange(slot.key, 'thinking_level', e.currentTarget.value)}
													>
														<option value="">
															{`${$i18n.t('echo.pantheon.default_option')} (${formatThinkingLevel($i18n.t, String(modelMeta?.thinking?.default_level || 'auto'))})`}
														</option>
														{#each thinkingLevels as lvl (lvl)}
															<option value={lvl}>{formatThinkingLevel($i18n.t, lvl)}</option>
														{/each}
													</select>
												</div>
											{/if}

											{#if serviceTiers.length > 0}
												<div class="flex flex-col gap-1">
													<label
														for={`pantheon-${scope}-${slot.key}-service_tier`}
														class="text-[11px] font-medium text-gray-700 dark:text-gray-300"
													>
														{$i18n.t('echo.pantheon.service_tier')}
													</label>
													<select
														id={`pantheon-${scope}-${slot.key}-service_tier`}
														class={inputClass}
														value={String(cfg.params?.service_tier ?? '')}
														disabled={isRowDisabled}
														on:change={(e) =>
															handleParamChange(slot.key, 'service_tier', e.currentTarget.value)}
													>
														<option value="">
															{selectedEngine?.service_tiers?.default_tier
																? `${$i18n.t('echo.pantheon.default_option')} (${formatServiceTier($i18n.t, selectedEngine.service_tiers.default_tier)})`
																: $i18n.t('echo.pantheon.default_option')}
														</option>
														{#each serviceTiers as tier (tier)}
															<option value={tier}>{formatServiceTier($i18n.t, tier)}</option>
														{/each}
													</select>
												</div>
											{/if}
										</div>
									{/if}
								</div>
							{/if}
						</div>
					{/each}
				</div>
			</div>
		{/if}
	{/each}
</div>
