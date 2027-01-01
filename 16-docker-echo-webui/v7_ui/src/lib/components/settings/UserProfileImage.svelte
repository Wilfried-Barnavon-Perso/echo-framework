<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import { WEBUI_API_BASE_URL } from '$lib/constants';
	import { safeImageUrl } from '$lib/utils/safeImageUrl';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	const GENDER_AVATARS: Record<'X' | 'M' | 'F', string> = {
		X: '/static/user-echo-neutre.png',
		M: '/static/user-echo-homme.png',
		F: '/static/user-echo-femme.png'
	};

	let {
		profileImageUrl = $bindable(''),
		userId = '',
		name = '',
		gender = 'X'
	}: {
		profileImageUrl?: string;
		userId?: string;
		name?: string;
		gender?: 'X' | 'M' | 'F';
	} = $props();

	let fileInputEl = $state<HTMLInputElement | null>(null);
	const initials = $derived(
		(name || 'E')
			.trim()
			.split(/\s+/)
			.slice(0, 2)
			.map((part) => part[0]?.toUpperCase() ?? '')
			.join('') || 'E'
	);

	function selectDefaultAvatar(targetGender: 'X' | 'M' | 'F') {
		profileImageUrl = GENDER_AVATARS[targetGender];
	}

	function useInitials() {
		const canvas = document.createElement('canvas');
		canvas.width = 256;
		canvas.height = 256;
		const ctx = canvas.getContext('2d');
		if (!ctx) return;
		ctx.fillStyle = '#1f2937';
		ctx.fillRect(0, 0, 256, 256);
		ctx.fillStyle = '#ffffff';
		ctx.font = 'bold 96px system-ui, sans-serif';
		ctx.textAlign = 'center';
		ctx.textBaseline = 'middle';
		ctx.fillText(initials, 128, 134);
		profileImageUrl = canvas.toDataURL('image/webp', 0.9);
	}

	async function handleFileUpload(event: Event) {
		const input = event.currentTarget as HTMLInputElement;
		const file = input.files?.[0];
		input.value = '';
		if (!file) return;
		const dataUrl = await new Promise<string>((resolve, reject) => {
			const reader = new FileReader();
			reader.onload = () => resolve(String(reader.result ?? ''));
			reader.onerror = () => reject(reader.error);
			reader.readAsDataURL(file);
		});
		const img = new Image();
		await new Promise<void>((resolve, reject) => {
			img.onload = () => resolve();
			img.onerror = () => reject(new Error('Invalid image'));
			img.src = dataUrl;
		});
		const size = 256;
		const canvas = document.createElement('canvas');
		canvas.width = size;
		canvas.height = size;
		const ctx = canvas.getContext('2d');
		if (!ctx) return;
		const minSide = Math.min(img.width, img.height);
		const sx = (img.width - minSide) / 2;
		const sy = (img.height - minSide) / 2;
		ctx.drawImage(img, sx, sy, minSide, minSide, 0, 0, size, size);
		profileImageUrl = canvas.toDataURL('image/webp', 0.9);
	}

	const fallbackAvatar = $derived(
		userId ? `${WEBUI_API_BASE_URL}/users/${encodeURIComponent(userId)}/profile/image` : GENDER_AVATARS[gender]
	);
	const previewSrc = $derived(
		profileImageUrl && profileImageUrl !== '/user.png' ? safeImageUrl(profileImageUrl) : fallbackAvatar
	);
</script>

<div class="flex flex-wrap items-center gap-4">
	<img
		src={previewSrc}
		alt={name || 'Avatar'}
		class="size-16 shrink-0 rounded-full border border-gray-200 object-cover dark:border-gray-700"
	/>
	<div class="flex flex-wrap items-center gap-2 text-xs">
		<input
			bind:this={fileInputEl}
			id="settings-account-avatar-upload"
			name="avatarFile"
			type="file"
			accept="image/*"
			onchange={(e) => void handleFileUpload(e)}
			class="sr-only"
		/>
		<button
			type="button"
			onclick={() => fileInputEl?.click()}
			class="rounded-lg border border-gray-200 px-2.5 py-1 hover:bg-gray-50 dark:border-gray-700 dark:hover:bg-gray-800"
		>
			{$i18n.t('echo.settings.avatar_upload', { defaultValue: 'Téléverser (WebP)' })}
		</button>
		<button
			type="button"
			onclick={useInitials}
			class="rounded-lg border border-gray-200 px-2.5 py-1 hover:bg-gray-50 dark:border-gray-700 dark:hover:bg-gray-800"
		>
			{$i18n.t('echo.settings.avatar_initials', { defaultValue: 'Initiales' })} ({initials})
		</button>
		<button
			type="button"
			onclick={() => selectDefaultAvatar(gender)}
			class="rounded-lg border border-gray-200 px-2.5 py-1 hover:bg-gray-50 dark:border-gray-700 dark:hover:bg-gray-800"
		>
			{$i18n.t('echo.settings.avatar_default', { defaultValue: 'Avatar ECHO' })}
		</button>
	</div>
</div>
