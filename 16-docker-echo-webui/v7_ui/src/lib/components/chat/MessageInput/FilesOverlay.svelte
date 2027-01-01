<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import i18n from '$lib/i18n';
	import { SHELL_LIMITS } from '$lib/constants';
	import { convertHeicToJpeg, isHeicImage } from '$lib/utils/editorJson';
	import Icon from '$lib/components/icons/Icon.svelte';

	let {
		show = false,
		onFiles
	}: {
		show?: boolean;
		onFiles?: (files: File[]) => void;
	} = $props();

	export async function normalizeFiles(files: File[]): Promise<File[]> {
		const out: File[] = [];
		for (const file of files) {
			if (isHeicImage(file)) {
				try {
					out.push(await convertHeicToJpeg(file));
					continue;
				} catch {
					// Fallback to original file if conversion fails.
				}
			}
			out.push(file);
		}
		return out;
	}

	export function createPastedTextFile(text: string): File {
		const ts = Date.now();
		return new File([text], `Pasted_Text_${ts}.txt`, {
			type: 'text/plain',
			lastModified: ts
		});
	}

	export async function handleClipboardPaste(event: ClipboardEvent): Promise<File[]> {
		const items = Array.from(event.clipboardData?.items ?? []);
		const pastedFiles: File[] = [];
		for (const item of items) {
			if (item.kind === 'file') {
				const f = item.getAsFile();
				if (f) pastedFiles.push(f);
			}
		}
		if (pastedFiles.length > 0) {
			event.preventDefault();
			const normalized = await normalizeFiles(pastedFiles);
			onFiles?.(normalized);
			return normalized;
		}
		const text = event.clipboardData?.getData('text/plain') ?? '';
		if (text.length > SHELL_LIMITS.pastedTextCharLimit) {
			event.preventDefault();
			const file = createPastedTextFile(text);
			onFiles?.([file]);
			return [file];
		}
		return [];
	}
</script>

{#if show}
	<div
		class="pointer-events-none fixed inset-0 z-[130] flex items-center justify-center bg-gray-900/50 p-6 backdrop-blur-xs"
	>
		<div
			class="flex w-full max-w-md flex-col items-center gap-3 rounded-3xl border-2 border-dashed border-white/80 bg-gray-900/80 px-8 py-10 text-center text-white shadow-2xl"
		>
			<Icon name="file" className="size-10 text-white/90" />
			<div class="text-base font-semibold">
				{$i18n.t('echo.composer.drop_files_title', { defaultValue: 'Add files' })}
			</div>
			<div class="text-xs text-white/75">
				{$i18n.t('echo.composer.drop_files_hint', {
					defaultValue: 'Drop files here to attach them to the conversation.'
				})}
			</div>
		</div>
	</div>
{/if}
