<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import MemberSelector, { type SelectedMember } from './MemberSelector.svelte';
	import Icon from '$lib/components/icons/Icon.svelte';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	export interface AccessGrantItem {
		principal_type: 'user' | 'anyone';
		principal_id: string;
		permission: 'read' | 'write';
	}

	let {
		accessGrants = $bindable<AccessGrantItem[]>([]),
		allowAnyone = true,
		allowWrite = true,
		idPrefix = 'access-control'
	}: {
		accessGrants?: AccessGrantItem[];
		allowAnyone?: boolean;
		allowWrite?: boolean;
		idPrefix?: string;
	} = $props();

	let pickerSelection = $state<SelectedMember[]>([]);

	const anyoneGrant = $derived(accessGrants.find((g) => g.principal_type === 'anyone') ?? null);
	const userGrants = $derived(accessGrants.filter((g) => g.principal_type === 'user'));

	const toggleAnyone = (enabled: boolean) => {
		const rest = accessGrants.filter((g) => g.principal_type !== 'anyone');
		accessGrants = enabled
			? [{ principal_type: 'anyone', principal_id: '*', permission: 'read' }, ...rest]
			: rest;
	};

	const setAnyonePermission = (permission: 'read' | 'write') => {
		accessGrants = accessGrants.map((g) =>
			g.principal_type === 'anyone' ? { ...g, permission } : g
		);
	};

	const addUserGrant = (member: SelectedMember) => {
		if (!accessGrants.some((g) => g.principal_type === 'user' && g.principal_id === member.id)) {
			accessGrants = [
				...accessGrants,
				{ principal_type: 'user', principal_id: member.id, permission: 'read' }
			];
		}
		pickerSelection = [];
	};

	const setUserPermission = (userId: string, permission: 'read' | 'write') => {
		accessGrants = accessGrants.map((g) =>
			g.principal_type === 'user' && g.principal_id === userId ? { ...g, permission } : g
		);
	};

	const removeUserGrant = (userId: string) => {
		accessGrants = accessGrants.filter(
			(g) => !(g.principal_type === 'user' && g.principal_id === userId)
		);
	};
</script>

<div class="flex flex-col gap-3">
	{#if allowAnyone}
		<div class="flex items-center justify-between gap-2 rounded-lg border border-gray-200 px-3 py-2 dark:border-gray-800">
			<label for="{idPrefix}-anyone" class="flex cursor-pointer items-center gap-2 text-xs text-gray-800 dark:text-gray-200">
				<input
					id="{idPrefix}-anyone"
					name="{idPrefix}_anyone"
					type="checkbox"
					checked={Boolean(anyoneGrant)}
					onchange={(e) => toggleAnyone((e.currentTarget as HTMLInputElement).checked)}
					class="size-4 rounded border-gray-300 accent-gray-900 dark:border-gray-600 dark:accent-white"
				/>
				<span>{$i18n.t('echo.access.anyone_label', { defaultValue: 'All authenticated users' })}</span>
			</label>
			{#if anyoneGrant && allowWrite}
				<select
					id="{idPrefix}-anyone-perm"
					name="{idPrefix}_anyone_permission"
					value={anyoneGrant.permission}
					onchange={(e) => setAnyonePermission((e.currentTarget as HTMLSelectElement).value as 'read' | 'write')}
					class="rounded-md border border-gray-200 bg-white px-2 py-1 text-xs dark:border-gray-700 dark:bg-gray-900"
				>
					<option value="read">{$i18n.t('echo.access.read', { defaultValue: 'Read' })}</option>
					<option value="write">{$i18n.t('echo.access.write', { defaultValue: 'Write' })}</option>
				</select>
			{/if}
		</div>
	{/if}

	<div class="flex flex-col gap-1.5">
		<span class="text-xs font-medium text-gray-600 dark:text-gray-300">
			{$i18n.t('echo.access.users_label', { defaultValue: 'Specific users' })}
		</span>
		<MemberSelector
			bind:selected={pickerSelection}
			excludeIds={userGrants.map((g) => g.principal_id)}
			inputId="{idPrefix}-user-search"
			inputName="{idPrefix}_user_search"
			onSelect={addUserGrant}
		/>
	</div>

	{#if userGrants.length > 0}
		<ul class="divide-y divide-gray-100 rounded-lg border border-gray-200 dark:divide-gray-800 dark:border-gray-800">
			{#each userGrants as grant (grant.principal_id)}
				<li class="flex items-center justify-between gap-2 px-3 py-2 text-xs">
					<span class="truncate font-mono text-gray-700 dark:text-gray-300">{grant.principal_id}</span>
					<div class="flex items-center gap-1.5">
						{#if allowWrite}
							<select
								id="{idPrefix}-perm-{grant.principal_id}"
								name="{idPrefix}_perm_{grant.principal_id}"
								value={grant.permission}
								onchange={(e) => setUserPermission(grant.principal_id, (e.currentTarget as HTMLSelectElement).value as 'read' | 'write')}
								class="rounded-md border border-gray-200 bg-white px-2 py-0.5 text-xs dark:border-gray-700 dark:bg-gray-900"
							>
								<option value="read">{$i18n.t('echo.access.read', { defaultValue: 'Read' })}</option>
								<option value="write">{$i18n.t('echo.access.write', { defaultValue: 'Write' })}</option>
							</select>
						{:else}
							<span class="text-gray-500">{$i18n.t('echo.access.read', { defaultValue: 'Read' })}</span>
						{/if}
						<button
							type="button"
							aria-label={$i18n.t('echo.common.delete')}
							onclick={() => removeUserGrant(grant.principal_id)}
							class="rounded p-1 text-gray-400 hover:bg-gray-100 hover:text-red-600 dark:hover:bg-gray-800"
						>
							<Icon name="trash" className="size-3.5" />
						</button>
					</div>
				</li>
			{/each}
		</ul>
	{/if}
</div>
