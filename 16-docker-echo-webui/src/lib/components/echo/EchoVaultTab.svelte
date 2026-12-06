<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 -->
<script lang="ts">
	import { onMount } from 'svelte';
	import { toast } from 'svelte-sonner';
	import Spinner from '$lib/components/common/Spinner.svelte';
	import {
		getEchoVaultSchemas,
		listEchoVaultSecrets,
		saveEchoVaultSecret,
		deleteEchoVaultSecret,
		type EchoVaultSecretItem,
		type EchoVaultSchemaField,
		type EchoVaultServiceSchema
	} from '$lib/apis/echo';
	import { echoVaultTarget, refreshEchoSshTargets } from '$lib/stores/echo';
	import { workspaceCounts } from '$lib/stores';

	let loading = true;
	let secrets: EchoVaultSecretItem[] = [];
	let brokerAvailable = true;
	let schemas: Record<string, EchoVaultServiceSchema> = {};

	let showAddModal = false;
	let modalMode: 'create' | 'update' = 'create';
	let editingEntry: EchoVaultSecretItem | null = null;
	let selectedSchemaKey: string | null = null;
	let newService = '';
	let newAccountId = '';
	let newSecret = '';
	type KvRow = { id: string; key: string; value: string; revealed: boolean; stored: boolean };

	let dynamicValues: Record<string, string> = {};
	let kvRows: Record<string, KvRow[]> = {};
	let kvSeq = 0;
	let revealedFields: Record<string, boolean> = {};
	let clearFields: Record<string, boolean> = {};
	let isSaving = false;
	let isDeleting = false;

	const nextKvRowId = (): string => `kv-${++kvSeq}-${Date.now()}`;

	const addKvRow = (fieldId: string) => {
		kvRows = {
			...kvRows,
			[fieldId]: [
				...(kvRows[fieldId] ?? []),
				{ id: nextKvRowId(), key: '', value: '', revealed: false, stored: false }
			]
		};
	};

	const removeKvRow = (fieldId: string, rowId: string) => {
		kvRows = {
			...kvRows,
			[fieldId]: (kvRows[fieldId] ?? []).filter((r) => r.id !== rowId)
		};
	};

	const VAULT_FIELD_CLASS =
		'w-full px-3 py-2 rounded-lg border border-gray-300 dark:border-gray-700 bg-gray-50 dark:bg-gray-800 text-gray-900 dark:text-white font-mono focus:outline-none focus:ring-1 focus:ring-amber-500 disabled:opacity-60 disabled:cursor-not-allowed';

	const N8N_FALLBACK_SCHEMA: EchoVaultServiceSchema = {
		name: 'Secrets de Workflows n8n',
		category: 'orchestration',
		modal_hint:
			'ECHO sélectionne automatiquement ce secret grâce à son rôle lors de la création d’un workflow, sans jamais voir sa valeur.',
		account_label: 'Identifiant court',
		account_placeholder: 'ex: stripe, notion, slack',
		account_default: '',
		account_pattern: '^[A-Z0-9_]+$',
		account_help: 'Lettres, chiffres et underscores (converti automatiquement en majuscules).',
		fields: [
			{ id: 'description', label: 'Rôle du secret', type: 'text', required: true, secret: false },
			{
				id: 'value',
				label: 'Valeur secrète (Clé API / Token)',
				type: 'password',
				required: true,
				secret: true,
				help: 'Clé API ou jeton injecté côté serveur lors de l’exécution du workflow.'
			}
		]
	};

	const CATEGORY_LABELS: Record<string, string> = {
		mcp_native: 'Connecteur intégré',
		mcp_builtin: 'Connecteur intégré',
		builtin: 'Connecteur intégré',
		mcp: 'Connecteur intégré',
		mcp_resident: 'Service résident',
		resident: 'Service résident',
		resident_service: 'Service résident',
		mcp_ephemeral: 'MCP local (Stdio)',
		mcp_remote: 'MCP distant (HTTP/SSE)',
		remote: 'Serveur distant',
		remote_mcp: 'MCP distant (HTTP/SSE)',
		remote_server: 'Serveur distant',
		orchestration: 'Orchestration & Infra'
	};

	const translateCategory = (category?: string): string => {
		if (!category) return 'Service externe';
		const normalized = category.trim().toLowerCase();
		return CATEGORY_LABELS[normalized] || category;
	};

	const getAccountCount = (serviceKey: string): number =>
		secrets.filter((s) => s.service === serviceKey).length;

	const isSecretField = (field: EchoVaultSchemaField): boolean =>
		Boolean(field.secret || field.type === 'password' || field.type === 'textarea_secret');

	const isFieldAlreadyStored = (fieldId: string): boolean =>
		modalMode === 'update' && Boolean(editingEntry?.configured_secret_fields?.includes(fieldId));

	const loadData = async () => {
		const token = localStorage?.token;
		if (!token) return;
		loading = true;
		try {
			const [secretsRes, schemasRes] = await Promise.all([
				listEchoVaultSecrets(token).catch(() => ({ items: [], count: 0 })),
				getEchoVaultSchemas(token).catch(() => ({ broker_available: false, schemas: {} }))
			]);
			secrets = Array.isArray(secretsRes?.items) ? secretsRes.items : [];
			workspaceCounts.update((counts) => ({ ...counts, vault: secrets.length }));
			brokerAvailable = schemasRes?.broker_available ?? false;
			const rawSchemas: Record<string, EchoVaultServiceSchema> = schemasRes?.schemas ?? {};
			schemas = {
				...rawSchemas,
				...(rawSchemas.n8n_workflows ? {} : { n8n_workflows: N8N_FALLBACK_SCHEMA })
			};
		} catch (e: any) {
			toast.error('Erreur chargement du coffre : ' + (e.message || ''));
		} finally {
			loading = false;
			if ($echoVaultTarget) {
				consumeVaultTarget($echoVaultTarget);
			}
		}
	};

	const consumeVaultTarget = (target: { openSchema?: string; ts?: number } | null) => {
		if (!target || loading) return;
		echoVaultTarget.set(null);
		if (target.openSchema && (target.openSchema === 'ssh' || target.openSchema in schemas)) {
			openSchemaModal(target.openSchema);
		}
	};

	$: if (!loading && $echoVaultTarget) {
		consumeVaultTarget($echoVaultTarget);
	}

	const openSchemaModal = (serviceKey: string) => {
		modalMode = 'create';
		editingEntry = null;
		clearFields = {};
		selectedSchemaKey = serviceKey;
		newService = serviceKey;
		newAccountId =
			getAccountCount(serviceKey) === 0 ? (schemas[serviceKey]?.account_default ?? 'default') : '';
		newSecret = '';
		const fields = schemas[serviceKey]?.fields ?? [];
		const nextValues: Record<string, string> = {};
		const nextKvRows: Record<string, KvRow[]> = {};
		for (const f of fields) {
			if (f.type === 'kv_list') {
				nextKvRows[f.id] = [];
			} else {
				nextValues[f.id] = f.default ?? '';
			}
		}
		dynamicValues = nextValues;
		kvRows = nextKvRows;
		revealedFields = {};
		showAddModal = true;
	};

	const openCustomModal = () => {
		modalMode = 'create';
		editingEntry = null;
		clearFields = {};
		selectedSchemaKey = null;
		newService = '';
		newAccountId = '';
		newSecret = '';
		dynamicValues = {};
		kvRows = {};
		revealedFields = {};
		showAddModal = true;
	};

	const openEditModal = (entry: EchoVaultSecretItem) => {
		modalMode = 'update';
		editingEntry = entry;
		clearFields = {};
		revealedFields = {};
		newService = entry.service;
		newAccountId = entry.account_id;
		newSecret = '';

		if (entry.service in schemas) {
			selectedSchemaKey = entry.service;
			const fields = schemas[entry.service]?.fields ?? [];
			const nextValues: Record<string, string> = {};
			const nextKvRows: Record<string, KvRow[]> = {};
			for (const f of fields) {
				if (f.type === 'kv_list') {
					const existingKeys = entry.secret_kv_keys?.[f.id] ?? [];
					nextKvRows[f.id] = existingKeys.map((k) => ({
						id: nextKvRowId(),
						key: k,
						value: '',
						revealed: false,
						stored: true
					}));
				} else {
					nextValues[f.id] = isSecretField(f)
						? ''
						: (entry.public_fields?.[f.id] ?? f.default ?? '');
				}
			}
			dynamicValues = nextValues;
			kvRows = nextKvRows;
		} else {
			selectedSchemaKey = null;
			dynamicValues = {};
			kvRows = {};
		}
		showAddModal = true;
	};

	const closeAddModal = () => {
		showAddModal = false;
		revealedFields = {};
		clearFields = {};
		kvRows = {};
		editingEntry = null;
	};

	$: activeSchema = selectedSchemaKey ? schemas[selectedSchemaKey] ?? null : null;
	$: activeSchemaFields = activeSchema?.fields ?? [];
	$: isDynamicSchemaMode = Boolean(selectedSchemaKey && activeSchemaFields.length > 0);

	const willSecretFieldBeActive = (fieldId: string): boolean => {
		if (clearFields[fieldId]) return false;
		if ((dynamicValues[fieldId] ?? '').trim().length > 0) return true;
		return (
			modalMode === 'update' &&
			Boolean(editingEntry?.configured_secret_fields?.includes(fieldId))
		);
	};

	const handleSaveSecret = async () => {
		const targetService = (selectedSchemaKey || newService).trim();
		let targetAccount = newAccountId.trim();

		if (!targetService || !targetAccount) {
			toast.error('Veuillez renseigner le service et l’identifiant de compte.');
			return;
		}

		if (targetService === 'n8n_workflows' && modalMode === 'create') {
			targetAccount = targetAccount.toUpperCase().replace(/[\s-]+/g, '_');
			newAccountId = targetAccount;
		}

		if (activeSchema?.account_pattern) {
			try {
				const pattern = new RegExp(activeSchema.account_pattern);
				if (!pattern.test(targetAccount)) {
					toast.error(
						activeSchema.account_help
							? `Identifiant invalide : ${activeSchema.account_help}`
							: `L'identifiant « ${targetAccount} » ne respecte pas le format attendu (${activeSchema.account_pattern}).`
					);
					return;
				}
			} catch {
				// Ignore invalid regex from remote schema
			}
		}

		const activeClearFields = Object.entries(clearFields)
			.filter(([, checked]) => Boolean(checked))
			.map(([fieldId]) => fieldId);

		let secretPayload = '';
		if (isDynamicSchemaMode) {
			const collected: Record<string, any> = {};
			for (const field of activeSchemaFields) {
				const isClearing = Boolean(clearFields[field.id]);

				if (field.type === 'kv_list') {
					if (isClearing) {
						continue;
					}
					const rows = kvRows[field.id] ?? [];
					const kvObj: Record<string, string> = {};
					for (const row of rows) {
						const k = row.key.trim();
						const val = row.value.trim();
						if (!k && !val) {
							continue;
						}
						if (!k) {
							toast.error(`Le champ « ${field.label} » contient une valeur sans nom de clé.`);
							return;
						}
						if (Object.prototype.hasOwnProperty.call(kvObj, k)) {
							toast.error(`Le champ « ${field.label} » contient une clé dupliquée (« ${k} »).`);
							return;
						}
						if (!row.stored && !val) {
							toast.error(
								`Veuillez saisir une valeur pour la clé « ${k} » dans « ${field.label} ».`
							);
							return;
						}
						kvObj[k] = row.stored && !val ? '' : val;
					}
					if (field.required && Object.keys(kvObj).length === 0) {
						toast.error(`Le champ « ${field.label} » est obligatoire.`);
						return;
					}
					if (modalMode === 'update' || Object.keys(kvObj).length > 0) {
						collected[field.id] = kvObj;
					}
					continue;
				}

				const val = isClearing ? '' : (dynamicValues[field.id] ?? '').trim();
				const isSec = isSecretField(field);
				const preservedExistingSecret =
					modalMode === 'update' &&
					isSec &&
					Boolean(editingEntry?.configured_secret_fields?.includes(field.id)) &&
					!isClearing;

				if (field.required && !val && !preservedExistingSecret) {
					toast.error(`Le champ « ${field.label} » est obligatoire.`);
					return;
				}

				if (val && field.json_kind) {
					try {
						const parsed = JSON.parse(val);
						if (field.json_kind === 'array' && !Array.isArray(parsed)) {
							toast.error(`Le champ « ${field.label} » doit être un tableau JSON valide.`);
							return;
						}
						if (
							field.json_kind === 'object' &&
							(typeof parsed !== 'object' || parsed === null || Array.isArray(parsed))
						) {
							toast.error(`Le champ « ${field.label} » doit être un objet JSON valide.`);
							return;
						}
					} catch {
						toast.error(`Le champ « ${field.label} » contient du JSON invalide.`);
						return;
					}
				}

				if (val) {
					collected[field.id] = val;
				}
			}

			if (activeSchema?.validation_rule === 'ssh_auth') {
				const portRaw = (dynamicValues['port'] ?? '').trim();
				if (portRaw) {
					const portNum = Number(portRaw);
					if (!/^\d+$/.test(portRaw) || !Number.isInteger(portNum) || portNum < 1 || portNum > 65535) {
						toast.error('Le port SSH doit être un entier compris entre 1 et 65535.');
						return;
					}
				}

				const hasPassword = willSecretFieldBeActive('password');
				const hasPrivateKey = willSecretFieldBeActive('private_key');
				if (!hasPassword && !hasPrivateKey) {
					toast.error(
						'Veuillez renseigner au moins un mot de passe SSH ou une clé privée SSH.'
					);
					return;
				}

				const hasCertificate = willSecretFieldBeActive('certificate');
				if (hasCertificate && !hasPrivateKey) {
					toast.error(
						'Un certificat SSH nécessite la présence d’une clé privée SSH active.'
					);
					return;
				}
			}

			if (modalMode === 'create' && Object.keys(collected).length === 0) {
				toast.error('Veuillez remplir au moins un champ.');
				return;
			}
			secretPayload = JSON.stringify(collected);
		} else {
			if (!newSecret.trim()) {
				toast.error('Veuillez renseigner le secret.');
				return;
			}
			secretPayload = newSecret.trim();
		}

		const token = localStorage?.token;
		if (!token) return;

		isSaving = true;
		try {
			await saveEchoVaultSecret(token, {
				service: targetService,
				account_id: targetAccount,
				secret: secretPayload,
				mode: modalMode,
				clear_fields: activeClearFields
			});
			toast.success(
				modalMode === 'update'
					? 'Identifiant mis à jour dans le coffre sécurisé.'
					: 'Identifiant enregistré dans le coffre sécurisé.'
			);
			closeAddModal();
			selectedSchemaKey = null;
			newService = '';
			newAccountId = '';
			newSecret = '';
			dynamicValues = {};
			kvRows = {};
			if (targetService === 'ssh') {
				void refreshEchoSshTargets(true);
			}
			await loadData();
		} catch (e: any) {
			toast.error('Échec de l’enregistrement : ' + (e.message || ''));
		} finally {
			isSaving = false;
		}
	};

	const handleDeleteSecret = async (service: string, accountId: string) => {
		if (!confirm(`Supprimer définitivement le secret pour [${service}] (${accountId}) ?`)) return;
		const token = localStorage?.token;
		if (!token) return;

		isDeleting = true;
		try {
			await deleteEchoVaultSecret(token, service, accountId);
			toast.success('Secret supprimé du coffre.');
			if (service === 'ssh') {
				void refreshEchoSshTargets(true);
			}
			await loadData();
		} catch (e: any) {
			toast.error('Échec de la suppression : ' + (e.message || ''));
		} finally {
			isDeleting = false;
		}
	};

	onMount(() => {
		loadData();
	});
</script>

<div class="flex flex-col w-full h-full p-4 md:p-6 space-y-6">
	<!-- En-tête Coffre & Identité -->
	<div class="flex flex-col md:flex-row md:items-center justify-between gap-4">
		<div>
			<h1 class="text-2xl font-bold tracking-tight text-gray-900 dark:text-gray-100 flex items-center gap-2">
				<svg class="w-5 h-5 text-amber-500 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
					<rect x="3" y="11" width="18" height="11" rx="2" ry="2" />
					<path d="M7 11V7a5 5 0 0 1 10 0v4" />
				</svg>
				<span>Coffre &amp; Identité</span>
			</h1>
			<p class="text-sm text-gray-500 dark:text-gray-400 mt-1">
				Connecteurs externes, comptes SSH et secrets chiffrés (AES-256-GCM) isolés de l'agent.
			</p>
		</div>

		<div class="flex items-center gap-2">
			<button
				type="button"
				class="px-3 py-2 text-xs rounded-xl bg-gray-100 dark:bg-gray-800 hover:bg-gray-200 dark:hover:bg-gray-700 font-medium transition"
				on:click={loadData}
				title="Actualiser"
			>
				Actualiser
			</button>
			<button
				type="button"
				class="px-4 py-2 text-xs rounded-xl bg-amber-500 hover:bg-amber-600 text-white font-medium shadow-sm transition flex items-center gap-1"
				on:click={openCustomModal}
			>
				<span>+ Secret personnalisé</span>
			</button>
		</div>
	</div>

	{#if loading}
		<div class="flex items-center justify-center h-48">
			<Spinner className="w-6 h-6 text-amber-500" />
		</div>
	{:else}
		<div class="space-y-6 max-w-5xl">
			<!-- Section Connecteurs & Outils Externes -->
			<div class="border border-gray-200 dark:border-gray-800 rounded-xl overflow-hidden bg-gray-50/50 dark:bg-gray-850/50">
				<div class="px-4 py-2.5 bg-gray-100/80 dark:bg-gray-800/80 border-b border-gray-200 dark:border-gray-800 flex items-center justify-between">
					<span class="font-bold text-xs text-gray-800 dark:text-gray-200 uppercase tracking-wide">
						Connecteurs &amp; Outils Externes
					</span>
					<span class="text-[11px] font-mono text-gray-500">{Object.keys(schemas).length} service(s)</span>
				</div>

				<div class="p-4 space-y-3">
					{#if !brokerAvailable}
						<div class="px-3 py-2 rounded-lg bg-amber-50 dark:bg-amber-950/30 border border-amber-200/80 dark:border-amber-800/50 text-amber-800 dark:text-amber-300 text-xs">
							Le catalogue complet des connecteurs externes est momentanément indisponible. Les connecteurs locaux et l'ajout personnalisé restent accessibles.
						</div>
					{/if}

					<div class="grid grid-cols-1 sm:grid-cols-2 gap-3">
						{#each Object.entries(schemas) as [serviceKey, schema] (serviceKey)}
							{@const configuredCount = secrets.filter((s) => s.service === serviceKey).length}
							{@const isOpenData = Boolean(schema.optional_only) && configuredCount === 0}
							<div class="flex items-center justify-between gap-3 p-3 rounded-lg bg-white dark:bg-gray-900 border border-gray-200/80 dark:border-gray-800/80 text-xs">
								<div class="min-w-0 space-y-1">
									<div class="font-semibold text-gray-900 dark:text-white truncate">
										{schema.name || serviceKey}
									</div>
									<div class="flex flex-wrap items-center gap-1.5">
										<span class="text-[10px] px-1.5 py-0.5 rounded bg-gray-100 dark:bg-gray-800 text-gray-600 dark:text-gray-300">
											{translateCategory(schema.category)}
										</span>
										{#if isOpenData}
											<span class="text-[10px] px-1.5 py-0.5 rounded bg-emerald-500/10 text-emerald-600 dark:text-emerald-400">
												Actif (Open Data)
											</span>
										{:else}
											<span class="text-[10px] px-1.5 py-0.5 rounded {configuredCount > 0
												? 'bg-emerald-500/10 text-emerald-600 dark:text-emerald-400'
												: 'bg-gray-100 dark:bg-gray-800 text-gray-400'}">
												{configuredCount} configuré{configuredCount > 1 ? 's' : ''}
											</span>
										{/if}
									</div>
								</div>

								<button
									type="button"
									class="px-2.5 py-1.5 rounded-lg text-xs font-medium shrink-0 transition {isOpenData || configuredCount > 0
										? 'bg-gray-100 dark:bg-gray-800 hover:bg-gray-200 dark:hover:bg-gray-700 text-gray-800 dark:text-gray-200'
										: 'bg-amber-500 hover:bg-amber-600 text-white shadow-sm'}"
									on:click={() => openSchemaModal(serviceKey)}
								>
									{isOpenData
										? 'Clés optionnelles'
										: configuredCount > 0
											? '+ Ajouter'
											: 'Configurer'}
								</button>
							</div>
						{/each}
					</div>
				</div>
			</div>

			<!-- Section Secrets enregistrés -->
			<div class="border border-gray-200 dark:border-gray-800 rounded-xl overflow-hidden bg-gray-50/50 dark:bg-gray-850/50">
				<div class="px-4 py-2.5 bg-gray-100/80 dark:bg-gray-800/80 border-b border-gray-200 dark:border-gray-800 flex items-center justify-between">
					<span class="font-bold text-xs text-gray-800 dark:text-gray-200 uppercase tracking-wide">
						Identifiants &amp; Secrets enregistrés
					</span>
					<span class="text-[11px] font-mono text-gray-500">{secrets.length} entrée(s)</span>
				</div>

				<div class="p-4">
					{#if secrets.length === 0}
						<div class="text-center py-6 text-xs text-gray-400">
							Aucun secret stocké dans le coffre sécurisé.
						</div>
					{:else}
						<div class="space-y-2">
							{#each secrets as s (`${s.service}:${s.account_id}`)}
								<div class="flex items-center justify-between gap-3 p-3 rounded-lg bg-white dark:bg-gray-900 border border-gray-200/80 dark:border-gray-800/80 font-mono text-xs">
									<div class="flex items-center gap-3 min-w-0">
										<div class="w-2 h-2 rounded-full bg-amber-500 shrink-0"></div>
										<div class="min-w-0">
											<div class="truncate">
												<span class="font-bold text-gray-900 dark:text-white">
													{schemas[s.service]?.name || s.service}
												</span>
												<span class="text-gray-400 text-[11px] ml-2">({s.account_id})</span>
											</div>
											{#if s.public_fields?.description}
												<div class="text-[11px] text-gray-500 dark:text-gray-400 truncate mt-0.5">
													{s.public_fields.description}
												</div>
											{/if}
										</div>
									</div>

									<div class="flex items-center gap-2 shrink-0">
										<span class="text-gray-400 text-xs hidden sm:inline">••••••••••••••••</span>
										<button
											type="button"
											class="text-amber-600 dark:text-amber-400 hover:text-amber-700 text-xs font-semibold px-2 py-1 rounded bg-amber-500/10 hover:bg-amber-500/20 transition"
											on:click={() => openEditModal(s)}
											disabled={isSaving || isDeleting}
										>
											Modifier
										</button>
										<button
											type="button"
											class="text-red-500 hover:text-red-700 text-xs font-semibold px-2 py-1 rounded bg-red-500/10 hover:bg-red-500/20 transition"
											on:click={() => handleDeleteSecret(s.service, s.account_id)}
											disabled={isDeleting}
										>
											Supprimer
										</button>
									</div>
								</div>
							{/each}
						</div>
					{/if}
				</div>
			</div>
		</div>
	{/if}

	<!-- Modale Ajout / Modification Secret & Configuration Connecteur -->
	{#if showAddModal}
		<div class="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/50 backdrop-blur-sm animate-in fade-in duration-150">
			<div class="w-full max-w-md max-h-[90vh] overflow-y-auto bg-white dark:bg-gray-900 border border-gray-200 dark:border-gray-800 rounded-2xl shadow-2xl p-5 space-y-4 text-xs">
				<div class="flex justify-between items-center pb-2 border-b border-gray-200 dark:border-gray-800">
					<h3 class="font-bold text-sm text-gray-900 dark:text-white">
						{#if modalMode === 'update'}
							Modifier {activeSchema?.name || editingEntry?.service} ({newAccountId})
						{:else}
							{activeSchema ? `Configurer ${activeSchema.name || selectedSchemaKey}` : 'Nouveau secret personnalisé'}
						{/if}
					</h3>
					<button
						type="button"
						class="text-gray-400 hover:text-gray-600 dark:hover:text-gray-200"
						on:click={closeAddModal}
					>
						✕
					</button>
				</div>

				<div role="group" class="space-y-3">
					{#if activeSchema?.modal_hint}
						<div class="px-3 py-2 rounded-lg bg-amber-50/70 dark:bg-amber-950/30 border border-amber-200/70 dark:border-amber-800/40 text-amber-800 dark:text-amber-300 text-[11px]">
							{activeSchema.modal_hint}
						</div>
					{/if}
					{#if !selectedSchemaKey}
						<div>
							<label for="vault-service-input" class="block text-gray-600 dark:text-gray-400 mb-1 font-semibold">
								Service / Fournisseur :
							</label>
							<input
								id="vault-service-input"
								name="echo-vault-service"
								type="text"
								autocomplete="off"
								autocorrect="off"
								autocapitalize="off"
								spellcheck="false"
								data-lpignore="true"
								data-1p-ignore
								data-form-type="other"
								disabled={modalMode === 'update'}
								class={VAULT_FIELD_CLASS}
								placeholder="ex: github, aws, notion"
								bind:value={newService}
							/>
						</div>
					{/if}

					<div>
						<label for="vault-account-input" class="block text-gray-600 dark:text-gray-400 mb-1 font-semibold">
							{activeSchema?.account_label || 'Identifiant du compte'} :<span class="text-red-500 ml-0.5">*</span>
						</label>
						<input
							id="vault-account-input"
							name="echo-vault-account"
							type="text"
							autocomplete="off"
							autocorrect="off"
							autocapitalize="off"
							spellcheck="false"
							data-lpignore="true"
							data-1p-ignore
							data-form-type="other"
							disabled={modalMode === 'update'}
							class={VAULT_FIELD_CLASS}
							placeholder={activeSchema?.account_placeholder ||
								(selectedSchemaKey === 'ssh'
									? 'ex: vps-prod, nas-local'
									: selectedSchemaKey
										? 'ex: default, pro, perso'
										: 'ex: user@domain.com ou principal')}
							bind:value={newAccountId}
						/>
						{#if activeSchema?.account_help}
							<p class="mt-1 text-[11px] text-gray-400">{activeSchema.account_help}</p>
						{/if}
					</div>

					{#if isDynamicSchemaMode}
						{#each activeSchemaFields as field (field.id)}
							{@const alreadyStored = isFieldAlreadyStored(field.id)}
							{@const fieldIsSecret = isSecretField(field)}
							<div>
								<div class="flex items-center justify-between gap-2 mb-1">
									<label for={`vault-field-${field.id}`} class="block text-gray-600 dark:text-gray-400 font-semibold">
										{field.label}{#if field.required}<span class="text-red-500 ml-0.5">*</span>{/if}
									</label>
									{#if fieldIsSecret && alreadyStored}
										<span class="text-[10px] px-1.5 py-0.5 rounded bg-emerald-500/10 text-emerald-600 dark:text-emerald-400 font-medium">
											Déjà enregistré
										</span>
									{/if}
								</div>

								{#if field.type === 'textarea_secret'}
									<div class="space-y-1">
										<div class="flex justify-end">
											<button
												type="button"
												class="text-[11px] text-amber-600 dark:text-amber-400 hover:underline"
												on:click={() => (revealedFields[field.id] = !revealedFields[field.id])}
											>
												{revealedFields[field.id] ? 'Masquer' : 'Afficher pour vérifier'}
											</button>
										</div>
										<textarea
											id={`vault-field-${field.id}`}
											name={`echo-vault-${field.id}`}
											rows="4"
											autocomplete="off"
											autocapitalize="off"
											spellcheck="false"
											data-lpignore="true"
											data-1p-ignore
											data-form-type="other"
											{...({ autocorrect: 'off' } as Record<string, string>)}
											disabled={Boolean(clearFields[field.id])}
											class="{VAULT_FIELD_CLASS} text-xs {revealedFields[field.id] ? '' : '[-webkit-text-security:disc]'}"
											placeholder={alreadyStored
												? 'Secret déjà enregistré — laisser vide pour conserver'
												: (field.placeholder || '-----BEGIN OPENSSH PRIVATE KEY-----')}
											bind:value={dynamicValues[field.id]}
										></textarea>
									</div>
								{:else if field.type === 'textarea'}
									<textarea
										id={`vault-field-${field.id}`}
										name={`echo-vault-${field.id}`}
										rows="3"
										autocomplete="off"
										autocapitalize="off"
										spellcheck="false"
										data-lpignore="true"
										data-1p-ignore
										data-form-type="other"
										{...({ autocorrect: 'off' } as Record<string, string>)}
										class="{VAULT_FIELD_CLASS} text-xs"
										placeholder={field.placeholder || ''}
										bind:value={dynamicValues[field.id]}
									></textarea>
								{:else if field.type === 'select'}
									<select
										id={`vault-field-${field.id}`}
										name={`echo-vault-${field.id}`}
										class={VAULT_FIELD_CLASS}
										bind:value={dynamicValues[field.id]}
									>
										{#each field.options ?? [] as opt (opt.value)}
											<option value={opt.value}>{opt.label}</option>
										{/each}
									</select>
								{:else if field.type === 'kv_list'}
									<div class="space-y-2">
										{#each kvRows[field.id] ?? [] as row (row.id)}
											<div class="flex items-center gap-1.5">
												<input
													id={`vault-field-${field.id}-key-${row.id}`}
													name={`echo-vault-${field.id}-key-${row.id}`}
													type="text"
													autocomplete="off"
													autocorrect="off"
													autocapitalize="off"
													spellcheck="false"
													data-lpignore="true"
													data-1p-ignore
													data-form-type="other"
													disabled={Boolean(clearFields[field.id])}
													class="w-2/5 px-2.5 py-1.5 rounded-lg border border-gray-300 dark:border-gray-700 bg-gray-50 dark:bg-gray-800 text-gray-900 dark:text-white font-mono text-xs focus:outline-none focus:ring-1 focus:ring-amber-500 disabled:opacity-60"
													placeholder={field.key_placeholder || 'Clé'}
													bind:value={row.key}
												/>
												<input
													id={`vault-field-${field.id}-val-${row.id}`}
													name={`echo-vault-${field.id}-val-${row.id}`}
													type="text"
													autocomplete="off"
													autocorrect="off"
													autocapitalize="off"
													spellcheck="false"
													data-lpignore="true"
													data-1p-ignore
													data-form-type="other"
													disabled={Boolean(clearFields[field.id])}
													class="flex-1 min-w-0 px-2.5 py-1.5 rounded-lg border border-gray-300 dark:border-gray-700 bg-gray-50 dark:bg-gray-800 text-gray-900 dark:text-white font-mono text-xs focus:outline-none focus:ring-1 focus:ring-amber-500 disabled:opacity-60 {row.revealed ? '' : '[-webkit-text-security:disc]'}"
													placeholder={row.stored
														? 'Enregistrée — laisser vide pour conserver'
														: (field.value_placeholder || 'Valeur')}
													bind:value={row.value}
												/>
												<button
													type="button"
													class="px-1.5 py-1 text-[11px] text-amber-600 dark:text-amber-400 hover:underline shrink-0"
													disabled={Boolean(clearFields[field.id])}
													on:click={() => {
														row.revealed = !row.revealed;
														kvRows = kvRows;
													}}
												>
													{row.revealed ? 'Masquer' : 'Afficher'}
												</button>
												<button
													type="button"
													class="px-1.5 py-1 text-xs text-gray-400 hover:text-red-500 shrink-0"
													title="Supprimer cette ligne"
													disabled={Boolean(clearFields[field.id])}
													on:click={() => removeKvRow(field.id, row.id)}
												>
													✕
												</button>
											</div>
										{/each}
										<button
											type="button"
											class="px-2.5 py-1 rounded-lg text-[11px] font-medium bg-gray-100 dark:bg-gray-800 hover:bg-gray-200 dark:hover:bg-gray-700 text-gray-700 dark:text-gray-300 transition"
											disabled={Boolean(clearFields[field.id])}
											on:click={() => addKvRow(field.id)}
										>
											+ Ajouter
										</button>
									</div>
								{:else if field.type === 'password'}
									<div class="space-y-1">
										<div class="flex justify-end">
											<button
												type="button"
												class="text-[11px] text-amber-600 dark:text-amber-400 hover:underline"
												on:click={() => (revealedFields[field.id] = !revealedFields[field.id])}
											>
												{revealedFields[field.id] ? 'Masquer' : 'Afficher'}
											</button>
										</div>
										<input
											id={`vault-field-${field.id}`}
											name={`echo-vault-${field.id}`}
											type="text"
											autocomplete="off"
											autocorrect="off"
											autocapitalize="off"
											spellcheck="false"
											data-lpignore="true"
											data-1p-ignore
											data-form-type="other"
											disabled={Boolean(clearFields[field.id])}
											class="{VAULT_FIELD_CLASS} {revealedFields[field.id] ? '' : '[-webkit-text-security:disc]'}"
											placeholder={alreadyStored
												? 'Secret déjà enregistré — laisser vide pour conserver'
												: (field.placeholder || '••••••••••••••••')}
											bind:value={dynamicValues[field.id]}
										/>
									</div>
								{:else}
									<input
										id={`vault-field-${field.id}`}
										name={`echo-vault-${field.id}`}
										type="text"
										autocomplete="off"
										autocorrect="off"
										autocapitalize="off"
										spellcheck="false"
										data-lpignore="true"
										data-1p-ignore
										data-form-type="other"
										class={VAULT_FIELD_CLASS}
										placeholder={field.placeholder || ''}
										bind:value={dynamicValues[field.id]}
									/>
								{/if}

								{#if fieldIsSecret && alreadyStored && !field.required}
									<label class="mt-1.5 inline-flex items-center gap-1.5 text-[11px] text-gray-500 dark:text-gray-400 cursor-pointer select-none">
										<input
											type="checkbox"
											class="rounded border-gray-300 dark:border-gray-700 text-amber-500 focus:ring-amber-500"
											bind:checked={clearFields[field.id]}
										/>
										<span>Effacer ce secret</span>
									</label>
								{/if}

								{#if field.help}
									<p class="mt-1 text-[11px] text-gray-400">{field.help}</p>
								{/if}
							</div>
						{/each}
					{:else}
						<div>
							<div class="flex items-center justify-between gap-2 mb-1">
								<label for="vault-secret-input" class="block text-gray-600 dark:text-gray-400 font-semibold">
									Secret / Clé d'accès :
								</label>
								<div class="flex items-center gap-2">
									{#if modalMode === 'update' && editingEntry?.has_secret}
										<span class="text-[10px] px-1.5 py-0.5 rounded bg-emerald-500/10 text-emerald-600 dark:text-emerald-400 font-medium">
											Déjà enregistré
										</span>
									{/if}
									<button
										type="button"
										class="text-[11px] text-amber-600 dark:text-amber-400 hover:underline"
										on:click={() => (revealedFields['_custom_secret'] = !revealedFields['_custom_secret'])}
									>
										{revealedFields['_custom_secret'] ? 'Masquer' : 'Afficher'}
									</button>
								</div>
							</div>
							<input
								id="vault-secret-input"
								name="echo-vault-custom-secret"
								type="text"
								autocomplete="off"
								autocorrect="off"
								autocapitalize="off"
								spellcheck="false"
								data-lpignore="true"
								data-1p-ignore
								data-form-type="other"
								class="{VAULT_FIELD_CLASS} {revealedFields['_custom_secret'] ? '' : '[-webkit-text-security:disc]'}"
								placeholder={modalMode === 'update' && editingEntry?.has_secret
									? 'Saisir une nouvelle valeur pour remplacer le secret'
									: '••••••••••••••••'}
								bind:value={newSecret}
							/>
						</div>
					{/if}
				</div>

				<div class="flex justify-end gap-2 pt-2 border-t border-gray-100 dark:border-gray-800">
					<button
						type="button"
						class="px-3 py-1.5 rounded-lg bg-gray-100 dark:bg-gray-800 hover:bg-gray-200 dark:hover:bg-gray-700 text-gray-700 dark:text-gray-300 font-medium transition"
						on:click={closeAddModal}
					>
						Annuler
					</button>
					<button
						type="button"
						class="px-4 py-1.5 rounded-lg bg-amber-500 hover:bg-amber-600 text-white font-medium shadow-sm transition disabled:opacity-50"
						on:click={handleSaveSecret}
						disabled={isSaving}
					>
						{isSaving
							? 'Enregistrement...'
							: modalMode === 'update'
								? 'Mettre à jour'
								: 'Enregistrer dans le coffre'}
					</button>
				</div>
			</div>
		</div>
	{/if}
</div>
