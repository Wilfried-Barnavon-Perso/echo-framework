<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 -->
<script lang="ts">
	import { getContext, onMount } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as i18nType } from 'i18next';
	import { toast } from 'svelte-sonner';
	import EchoSpinner from '$lib/components/echo/ui/EchoSpinner.svelte';
	import EchoConfirmDialog from '$lib/components/echo/ui/EchoConfirmDialog.svelte';
	import {
		getEchoVaultSchemas,
		listEchoVaultSecrets,
		saveEchoVaultSecret,
		deleteEchoVaultSecret,
		getEchoRemotePermissionsDefaults,
		updateEchoRemotePermissionsDefaults,
		type EchoRemotePermissions,
		type EchoVaultSecretItem,
		type EchoVaultSchemaField,
		type EchoVaultServiceSchema
	} from '$lib/apis/echo';
	import {
		DEFAULT_ECHO_REMOTE_PERMISSIONS,
		echoVaultTarget,
		refreshEchoSshTargets
	} from '$lib/stores/echo';
	import { workspaceCounts } from '$lib/stores';

	let loading = true;
	let secrets: EchoVaultSecretItem[] = [];
	let brokerAvailable = true;
	let rawSchemas: Record<string, EchoVaultServiceSchema> = {};
	let schemas: Record<string, EchoVaultServiceSchema> = {};

	const i18n: Writable<i18nType> = getContext('i18n');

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

	let remotePermsDefaults: EchoRemotePermissions = { ...DEFAULT_ECHO_REMOTE_PERMISSIONS };
	let remotePermsSavingKey: keyof EchoRemotePermissions | null = null;

	const REMOTE_PERM_ITEMS: Array<{
		key: keyof EchoRemotePermissions;
		labelKey: string;
		descKey: string;
	}> = [
		{
			key: 'ssh_read',
			labelKey: 'echo.remote_perms.ssh_read',
			descKey: 'echo.remote_perms.ssh_read_desc'
		},
		{
			key: 'ssh_exec',
			labelKey: 'echo.remote_perms.ssh_exec',
			descKey: 'echo.remote_perms.ssh_exec_desc'
		},
		{
			key: 'sftp_ro',
			labelKey: 'echo.remote_perms.sftp_ro',
			descKey: 'echo.remote_perms.sftp_ro_desc'
		},
		{
			key: 'sftp_rw',
			labelKey: 'echo.remote_perms.sftp_rw',
			descKey: 'echo.remote_perms.sftp_rw_desc'
		}
	];

	const loadRemotePermsDefaults = async () => {
		const token = localStorage?.token;
		if (!token) return;
		try {
			const res = await getEchoRemotePermissionsDefaults(token);
			if (res) {
				remotePermsDefaults = { ...DEFAULT_ECHO_REMOTE_PERMISSIONS, ...res };
			}
		} catch {
			// Conserver les valeurs par défaut locales si le backend ne répond pas
		}
	};

	const handleToggleRemotePermDefault = async (key: keyof EchoRemotePermissions) => {
		if (remotePermsSavingKey !== null) return;
		const token = localStorage?.token;
		if (!token) return;
		const prev = { ...remotePermsDefaults };
		const nextVal = !prev[key];
		remotePermsDefaults = { ...prev, [key]: nextVal };
		remotePermsSavingKey = key;
		try {
			const updated = await updateEchoRemotePermissionsDefaults(token, { [key]: nextVal });
			if (updated) {
				remotePermsDefaults = { ...DEFAULT_ECHO_REMOTE_PERMISSIONS, ...updated };
			}
			toast.success($i18n.t('echo.vault.remote_perms_saved'));
		} catch (e: any) {
			remotePermsDefaults = prev;
			toast.error(e?.message || $i18n.t('echo.api.remote_permissions_error'));
		} finally {
			remotePermsSavingKey = null;
		}
	};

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

	const buildN8nFallbackSchema = (): EchoVaultServiceSchema => ({
		name: $i18n.t('echo.vault.n8n_name'),
		category: 'orchestration',
		modal_hint: $i18n.t('echo.vault.n8n_modal_hint'),
		account_label: $i18n.t('echo.vault.n8n_account_label'),
		account_placeholder: $i18n.t('echo.vault.n8n_account_placeholder'),
		account_default: '',
		account_pattern: '^[A-Z0-9_]+$',
		account_help: $i18n.t('echo.vault.n8n_account_help'),
		fields: [
			{
				id: 'description',
				label: $i18n.t('echo.vault.n8n_field_desc_label'),
				type: 'text',
				required: true,
				secret: false
			},
			{
				id: 'value',
				label: $i18n.t('echo.vault.n8n_field_val_label'),
				type: 'password',
				required: true,
				secret: true,
				help: $i18n.t('echo.vault.n8n_field_val_help')
			}
		]
	});

	$: if ($i18n) {
		schemas = {
			...rawSchemas,
			...(rawSchemas.n8n_workflows ? {} : { n8n_workflows: buildN8nFallbackSchema() })
		};
	}

	const translateCategory = (category?: string): string => {
		if (!category) return $i18n.t('echo.vault.cat_external');
		switch (category.trim().toLowerCase()) {
			case 'mcp_native':
			case 'mcp_builtin':
			case 'builtin':
			case 'mcp':
				return $i18n.t('echo.vault.cat_builtin');
			case 'mcp_resident':
			case 'resident':
			case 'resident_service':
				return $i18n.t('echo.vault.cat_resident');
			case 'mcp_ephemeral':
				return $i18n.t('echo.vault.cat_ephemeral');
			case 'mcp_remote':
			case 'remote_mcp':
				return $i18n.t('echo.vault.cat_remote_mcp');
			case 'remote':
			case 'remote_server':
				return $i18n.t('echo.vault.cat_remote');
			case 'orchestration':
				return $i18n.t('echo.vault.cat_orchestration');
			default:
				return category;
		}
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
			rawSchemas = schemasRes?.schemas ?? {};
			schemas = {
				...rawSchemas,
				...(rawSchemas.n8n_workflows ? {} : { n8n_workflows: buildN8nFallbackSchema() })
			};
		} catch (e: any) {
			toast.error($i18n.t('echo.vault.load_error', { message: e.message || '' }));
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
			toast.error($i18n.t('echo.vault.service_account_required'));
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
							? $i18n.t('echo.vault.invalid_id_help', { help: activeSchema.account_help })
							: $i18n.t('echo.vault.invalid_id_pattern', {
									account: targetAccount,
									pattern: activeSchema.account_pattern
								})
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
							toast.error($i18n.t('echo.vault.kv_missing_key', { field: field.label }));
							return;
						}
						if (Object.prototype.hasOwnProperty.call(kvObj, k)) {
							toast.error(
								$i18n.t('echo.vault.kv_duplicate_key', { field: field.label, key: k })
							);
							return;
						}
						if (!row.stored && !val) {
							toast.error(
								$i18n.t('echo.vault.kv_missing_value', { key: k, field: field.label })
							);
							return;
						}
						kvObj[k] = row.stored && !val ? '' : val;
					}
					if (field.required && Object.keys(kvObj).length === 0) {
						toast.error($i18n.t('echo.vault.field_required', { field: field.label }));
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
					toast.error($i18n.t('echo.vault.field_required', { field: field.label }));
					return;
				}

				if (val && field.json_kind) {
					try {
						const parsed = JSON.parse(val);
						if (field.json_kind === 'array' && !Array.isArray(parsed)) {
							toast.error($i18n.t('echo.vault.field_json_array', { field: field.label }));
							return;
						}
						if (
							field.json_kind === 'object' &&
							(typeof parsed !== 'object' || parsed === null || Array.isArray(parsed))
						) {
							toast.error($i18n.t('echo.vault.field_json_object', { field: field.label }));
							return;
						}
					} catch {
						toast.error($i18n.t('echo.vault.field_json_invalid', { field: field.label }));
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
						toast.error($i18n.t('echo.vault.ssh_invalid_port'));
						return;
					}
				}

				const hasPassword = willSecretFieldBeActive('password');
				const hasPrivateKey = willSecretFieldBeActive('private_key');
				if (!hasPassword && !hasPrivateKey) {
					toast.error($i18n.t('echo.vault.ssh_auth_required'));
					return;
				}

				const hasCertificate = willSecretFieldBeActive('certificate');
				if (hasCertificate && !hasPrivateKey) {
					toast.error($i18n.t('echo.vault.ssh_cert_requires_key'));
					return;
				}
			}

			if (modalMode === 'create' && Object.keys(collected).length === 0) {
				toast.error($i18n.t('echo.vault.at_least_one_field'));
				return;
			}
			secretPayload = JSON.stringify(collected);
		} else {
			if (!newSecret.trim()) {
				toast.error($i18n.t('echo.vault.secret_required'));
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
					? $i18n.t('echo.vault.update_success')
					: $i18n.t('echo.vault.create_success')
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
			toast.error($i18n.t('echo.vault.save_error', { message: e.message || '' }));
		} finally {
			isSaving = false;
		}
	};

	let showDeleteConfirm = false;
	let deleteTarget: { service: string; accountId: string } | null = null;

	const handleDeleteSecret = (service: string, accountId: string) => {
		deleteTarget = { service, accountId };
		showDeleteConfirm = true;
	};

	const confirmDeleteSecret = async () => {
		const target = deleteTarget;
		if (!target) return;
		const { service, accountId } = target;
		const token = localStorage?.token;
		if (!token) {
			deleteTarget = null;
			return;
		}

		isDeleting = true;
		try {
			await deleteEchoVaultSecret(token, service, accountId);
			toast.success($i18n.t('echo.vault.delete_success'));
			if (service === 'ssh') {
				void refreshEchoSshTargets(true);
			}
			await loadData();
		} catch (e: any) {
			toast.error($i18n.t('echo.vault.delete_error', { message: e.message || '' }));
		} finally {
			isDeleting = false;
			deleteTarget = null;
		}
	};

	onMount(() => {
		loadData();
		void loadRemotePermsDefaults();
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
				<span>{$i18n.t('echo.vault.title')}</span>
			</h1>
			<p class="text-sm text-gray-500 dark:text-gray-400 mt-1">
				{$i18n.t('echo.vault.subtitle')}
			</p>
		</div>

		<div class="flex items-center gap-2">
			<button
				type="button"
				class="px-3 py-2 text-xs rounded-xl bg-gray-100 dark:bg-gray-800 hover:bg-gray-200 dark:hover:bg-gray-700 font-medium transition"
				on:click={loadData}
				title={$i18n.t('echo.vault.refresh')}
			>
				{$i18n.t('echo.vault.refresh')}
			</button>
			<button
				type="button"
				class="px-4 py-2 text-xs rounded-xl bg-amber-500 hover:bg-amber-600 text-white font-medium shadow-sm transition flex items-center gap-1"
				on:click={openCustomModal}
			>
				<span>{$i18n.t('echo.vault.new_custom_secret_btn')}</span>
			</button>
		</div>
	</div>

	{#if loading}
		<div class="flex items-center justify-center h-48">
			<EchoSpinner className="w-6 h-6 text-amber-500" />
		</div>
	{:else}
		<div class="space-y-6 max-w-5xl">
			<!-- Section Connecteurs & Outils Externes -->
			<div class="border border-gray-200 dark:border-gray-800 rounded-xl overflow-hidden bg-gray-50/50 dark:bg-gray-850/50">
				<div class="px-4 py-2.5 bg-gray-100/80 dark:bg-gray-800/80 border-b border-gray-200 dark:border-gray-800 flex items-center justify-between">
					<span class="font-bold text-xs text-gray-800 dark:text-gray-200 uppercase tracking-wide">
						{$i18n.t('echo.vault.connectors_title')}
					</span>
					<span class="text-[11px] font-mono text-gray-500">
						{$i18n.t('echo.vault.services_count', { count: Object.keys(schemas).length })}
					</span>
				</div>

				<div class="p-4 space-y-3">
					{#if !brokerAvailable}
						<div class="px-3 py-2 rounded-lg bg-amber-50 dark:bg-amber-950/30 border border-amber-200/80 dark:border-amber-800/50 text-amber-800 dark:text-amber-300 text-xs">
							{$i18n.t('echo.vault.broker_unavailable')}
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
												{$i18n.t('echo.vault.open_data_active')}
											</span>
										{:else}
											<span class="text-[10px] px-1.5 py-0.5 rounded {configuredCount > 0
												? 'bg-emerald-500/10 text-emerald-600 dark:text-emerald-400'
												: 'bg-gray-100 dark:bg-gray-800 text-gray-400'}">
												{configuredCount > 1
													? $i18n.t('echo.vault.configured_plural', { count: configuredCount })
													: $i18n.t('echo.vault.configured_singular', { count: configuredCount })}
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
										? $i18n.t('echo.vault.optional_keys')
										: configuredCount > 0
											? $i18n.t('echo.vault.add_action')
											: $i18n.t('echo.vault.configure_action')}
								</button>
							</div>
						{/each}
					</div>
				</div>
			</div>

			<!-- Section Droits agent par défaut (SSH & SFTP) -->
			<div class="border border-gray-200 dark:border-gray-800 rounded-xl overflow-hidden bg-gray-50/50 dark:bg-gray-850/50">
				<div class="px-4 py-2.5 bg-gray-100/80 dark:bg-gray-800/80 border-b border-gray-200 dark:border-gray-800 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-1">
					<span class="font-bold text-xs text-gray-800 dark:text-gray-200 uppercase tracking-wide">
						{$i18n.t('echo.vault.remote_perms_title')}
					</span>
					<span class="text-[11px] text-gray-500 dark:text-gray-400">
						{$i18n.t('echo.vault.remote_perms_subtitle')}
					</span>
				</div>

				<div class="p-4 grid grid-cols-1 sm:grid-cols-2 gap-3">
					{#each REMOTE_PERM_ITEMS as item (item.key)}
						{@const enabled = remotePermsDefaults[item.key]}
						{@const savingThis = remotePermsSavingKey === item.key}
						<div class="flex items-center justify-between gap-3 p-3 rounded-lg bg-white dark:bg-gray-900 border border-gray-200/80 dark:border-gray-800/80 text-xs">
							<div class="min-w-0 space-y-0.5">
								<div class="font-semibold text-gray-900 dark:text-white truncate">
									{$i18n.t(item.labelKey)}
								</div>
								<div class="text-[11px] text-gray-500 dark:text-gray-400 leading-snug">
									{$i18n.t(item.descKey)}
								</div>
							</div>

							<button
								type="button"
								role="switch"
								aria-checked={enabled}
								aria-label={$i18n.t(item.labelKey)}
								disabled={remotePermsSavingKey !== null}
								class="relative inline-flex h-5 w-9 shrink-0 cursor-pointer items-center rounded-full border-2 border-transparent transition-colors duration-150 focus:outline-none focus:ring-2 focus:ring-amber-500/50 disabled:opacity-50 disabled:cursor-not-allowed {enabled
									? 'bg-emerald-500'
									: 'bg-gray-300 dark:bg-gray-700'}"
								on:click={() => handleToggleRemotePermDefault(item.key)}
							>
								<span
									class="pointer-events-none inline-block h-4 w-4 transform rounded-full bg-white shadow transition duration-150 {enabled
										? 'translate-x-4'
										: 'translate-x-0'} {savingThis ? 'animate-pulse' : ''}"
								></span>
							</button>
						</div>
					{/each}
				</div>
			</div>

			<!-- Section Secrets enregistrés -->
			<div class="border border-gray-200 dark:border-gray-800 rounded-xl overflow-hidden bg-gray-50/50 dark:bg-gray-850/50">
				<div class="px-4 py-2.5 bg-gray-100/80 dark:bg-gray-800/80 border-b border-gray-200 dark:border-gray-800 flex items-center justify-between">
					<span class="font-bold text-xs text-gray-800 dark:text-gray-200 uppercase tracking-wide">
						{$i18n.t('echo.vault.secrets_title')}
					</span>
					<span class="text-[11px] font-mono text-gray-500">
						{$i18n.t('echo.vault.entries_count', { count: secrets.length })}
					</span>
				</div>

				<div class="p-4">
					{#if secrets.length === 0}
						<div class="text-center py-6 text-xs text-gray-400">
							{$i18n.t('echo.vault.no_secrets')}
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
											{$i18n.t('echo.vault.edit_action')}
										</button>
										<button
											type="button"
											class="text-red-500 hover:text-red-700 text-xs font-semibold px-2 py-1 rounded bg-red-500/10 hover:bg-red-500/20 transition"
											on:click={() => handleDeleteSecret(s.service, s.account_id)}
											disabled={isDeleting}
										>
											{$i18n.t('echo.common.delete')}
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
							{$i18n.t('echo.vault.modal_edit_title', {
								name: activeSchema?.name || editingEntry?.service,
								account: newAccountId
							})}
						{:else}
							{activeSchema
								? $i18n.t('echo.vault.modal_configure_title', {
										name: activeSchema.name || selectedSchemaKey
									})
								: $i18n.t('echo.vault.modal_custom_title')}
						{/if}
					</h3>
					<button
						type="button"
						aria-label={$i18n.t('echo.common.close')}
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
								{$i18n.t('echo.vault.field_service_label')} :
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
								placeholder={$i18n.t('echo.vault.field_service_placeholder')}
								bind:value={newService}
							/>
						</div>
					{/if}

					<div>
						<label for="vault-account-input" class="block text-gray-600 dark:text-gray-400 mb-1 font-semibold">
							{activeSchema?.account_label || $i18n.t('echo.vault.field_account_default_label')} :<span class="text-red-500 ml-0.5">*</span>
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
									? $i18n.t('echo.vault.account_placeholder_ssh')
									: selectedSchemaKey
										? $i18n.t('echo.vault.account_placeholder_schema')
										: $i18n.t('echo.vault.account_placeholder_custom'))}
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
											{$i18n.t('echo.vault.already_stored')}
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
												{revealedFields[field.id]
													? $i18n.t('echo.vault.hide')
													: $i18n.t('echo.vault.show_to_verify')}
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
												? $i18n.t('echo.vault.secret_already_stored_placeholder')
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
													placeholder={field.key_placeholder || $i18n.t('echo.vault.kv_key_placeholder')}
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
														? $i18n.t('echo.vault.kv_stored_placeholder')
														: (field.value_placeholder || $i18n.t('echo.vault.kv_value_placeholder'))}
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
													{row.revealed ? $i18n.t('echo.vault.hide') : $i18n.t('echo.vault.show')}
												</button>
												<button
													type="button"
													class="px-1.5 py-1 text-xs text-gray-400 hover:text-red-500 shrink-0"
													title={$i18n.t('echo.vault.kv_remove_row')}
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
											{$i18n.t('echo.vault.add_action')}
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
												{revealedFields[field.id] ? $i18n.t('echo.vault.hide') : $i18n.t('echo.vault.show')}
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
												? $i18n.t('echo.vault.secret_already_stored_placeholder')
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
										<span>{$i18n.t('echo.vault.clear_secret')}</span>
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
									{$i18n.t('echo.vault.field_custom_secret_label')} :
								</label>
								<div class="flex items-center gap-2">
									{#if modalMode === 'update' && editingEntry?.has_secret}
										<span class="text-[10px] px-1.5 py-0.5 rounded bg-emerald-500/10 text-emerald-600 dark:text-emerald-400 font-medium">
											{$i18n.t('echo.vault.already_stored')}
										</span>
									{/if}
									<button
										type="button"
										class="text-[11px] text-amber-600 dark:text-amber-400 hover:underline"
										on:click={() => (revealedFields['_custom_secret'] = !revealedFields['_custom_secret'])}
									>
										{revealedFields['_custom_secret'] ? $i18n.t('echo.vault.hide') : $i18n.t('echo.vault.show')}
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
									? $i18n.t('echo.vault.custom_secret_update_placeholder')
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
						{$i18n.t('echo.common.cancel')}
					</button>
					<button
						type="button"
						class="px-4 py-1.5 rounded-lg bg-amber-500 hover:bg-amber-600 text-white font-medium shadow-sm transition disabled:opacity-50"
						on:click={handleSaveSecret}
						disabled={isSaving}
					>
						{isSaving
							? $i18n.t('echo.vault.saving')
							: modalMode === 'update'
								? $i18n.t('echo.vault.update_action')
								: $i18n.t('echo.vault.save_in_vault')}
					</button>
				</div>
			</div>
		</div>
	{/if}

	<EchoConfirmDialog
		bind:show={showDeleteConfirm}
		title={$i18n.t('echo.common.delete')}
		message={$i18n.t('echo.vault.delete_confirm', {
			service: deleteTarget?.service ?? '',
			account: deleteTarget?.accountId ?? ''
		})}
		confirmLabel={$i18n.t('echo.common.delete')}
		cancelLabel={$i18n.t('echo.common.cancel')}
		on:confirm={confirmDeleteSecret}
		on:cancel={() => (deleteTarget = null)}
	/>
</div>
