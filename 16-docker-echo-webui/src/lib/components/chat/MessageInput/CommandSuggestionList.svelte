<script lang="ts">
	import SlashCommands from './Commands/SlashCommands.svelte';
	import Knowledge from './Commands/Knowledge.svelte';
	import Emojis from './Commands/Emojis.svelte';
	import DropdownMenu from '$lib/components/common/DropdownMenu.svelte';

	export let char = '';
	export let query = '';
	export let command: (payload: {
		id: string;
		label: string;
		content?: string;
		type?: string;
	}) => void;

	export let onUpload: (e: any) => void = () => {};
	export let onComments: () => void = () => {};
	export let onSideChat: () => void = () => {};
	export let onFork: () => void = () => {};
	export let onSettings: () => void = () => {};
	export let onTemporary: () => void = () => {};
	export let insertTextHandler: (text: string) => void = () => {};
	export let canComments: boolean | (() => boolean) = false;
	export let canSideChat: boolean | (() => boolean) = false;
	export let canFork: boolean | (() => boolean) = false;
	export let forkDisabled: boolean | (() => boolean) = false;
	export let canCompact: boolean | (() => boolean) = false;
	export let compactDisabled: boolean | (() => boolean) = false;
	export let canTemporary: boolean | (() => boolean) = false;
	export let temporaryEnabled: boolean | (() => boolean) = false;
	export let hasChatContent = false;
	export let fileUploadEnabled: boolean | (() => boolean) = true;

	$: commentsAvailable = typeof canComments === 'function' ? canComments() : canComments;
	$: sideChatAvailable = typeof canSideChat === 'function' ? canSideChat() : canSideChat;
	$: forkAvailable = typeof canFork === 'function' ? canFork() : canFork;
	$: isForkDisabled = typeof forkDisabled === 'function' ? forkDisabled() : forkDisabled;
	$: compactAvailable = typeof canCompact === 'function' ? canCompact() : canCompact;
	$: isCompactDisabled = typeof compactDisabled === 'function' ? compactDisabled() : compactDisabled;
	$: temporaryAvailable = typeof canTemporary === 'function' ? canTemporary() : canTemporary;
	$: isTemporaryEnabled =
		typeof temporaryEnabled === 'function' ? temporaryEnabled() : temporaryEnabled;
	$: isFileUploadEnabled =
		typeof fileUploadEnabled === 'function' ? fileUploadEnabled() : fileUploadEnabled;

	let suggestionElement: any = null;
	let filteredItems: any[] = [];

	const onKeyDown = (event: KeyboardEvent) => {
		if (!['ArrowUp', 'ArrowDown', 'Enter', 'Tab', 'Escape'].includes(event.key)) return false;
		if ((filteredItems ?? []).length === 0) return false;

		if (event.key === 'ArrowUp') {
			suggestionElement?.selectUp();
			const item = document.querySelector(`[data-selected="true"]`);
			item?.scrollIntoView({ block: 'center', inline: 'nearest', behavior: 'instant' });
			return true;
		}
		if (event.key === 'ArrowDown') {
			suggestionElement?.selectDown();
			const item = document.querySelector(`[data-selected="true"]`);
			item?.scrollIntoView({ block: 'center', inline: 'nearest', behavior: 'instant' });
			return true;
		}
		if (event.key === 'Enter' || event.key === 'Tab') {
			suggestionElement?.select();
			event.preventDefault();
			return true;
		}
		if (event.key === 'Escape') {
			return true;
		}
		return false;
	};

	// This method will be called from the suggestion renderer
	// @ts-ignore
	export function _onKeyDown(event: KeyboardEvent) {
		return onKeyDown(event);
	}
</script>

<div
	class={(filteredItems ?? []).length > 0 ? '' : 'hidden'}
	id={(filteredItems ?? []).length > 0 ? 'suggestions-container' : undefined}
>
	<DropdownMenu className="w-72 max-w-[calc(100vw-1rem)] overflow-x-hidden font-sans text-xs">
		<div class="max-h-60 overflow-y-auto overflow-x-hidden scrollbar-thin">
			{#if char === '/'}
				<SlashCommands
					bind:this={suggestionElement}
					{query}
					bind:filteredItems
					canComments={commentsAvailable}
					canSideChat={sideChatAvailable}
					canFork={forkAvailable}
					forkDisabled={isForkDisabled}
					canCompact={compactAvailable}
					compactDisabled={isCompactDisabled}
					canTemporary={temporaryAvailable}
					temporaryEnabled={isTemporaryEnabled}
					{hasChatContent}
					onSelect={(e) => {
						const { type, data } = e;

						if (type === 'echo_command') {
							const cleanLabel = String(data.slash || data.id).replace(/^\//, '');
							command({
								id: `CMD:${data.id}|${cleanLabel}`,
								label: cleanLabel,
								type: 'echo_command'
							});
							return;
						}

						if (type === 'prompt') {
							command({
								id: data.command,
								label: data.command,
								content: data.content,
								type: 'prompt'
							});
						} else if (type === 'command' && data.id === 'comments') {
							command({ id: data.id, label: data.id });
							onComments();
						} else if (type === 'command' && data.id === 'side') {
							command({ id: data.id, label: data.id });
							onSideChat();
						} else if (type === 'command' && data.id === 'fork') {
							command({ id: data.id, label: data.id });
							onFork();
						} else if (type === 'command' && data.id === 'compact') {
							command({
								id: 'CMD:compact|compact',
								label: 'compact',
								type: 'echo_command'
							});
						} else if (type === 'command' && data.id === 'settings') {
							command({ id: data.id, label: data.id });
							onSettings();
						} else if (type === 'command' && data.id === 'temporary') {
							command({ id: data.id, label: data.id });
							onTemporary();
						}
					}}
				/>
			{:else if char === '#'}
				<Knowledge
					bind:this={suggestionElement}
					{query}
					fileUploadEnabled={isFileUploadEnabled}
					bind:filteredItems
					onSelect={(e) => {
						const { type, data } = e;

						if (type === 'knowledge') {
							insertTextHandler('');

							onUpload({
								type: 'file',
								data: data
							});
						} else if (type === 'web') {
							insertTextHandler('');

							onUpload({
								type: 'web',
								data: data
							});
						}
					}}
				/>
			{:else if char === ':'}
				<Emojis
					bind:this={suggestionElement}
					{query}
					bind:filteredItems
					onSelect={(e) => {
						const { type, data } = e;

						if (type === 'emoji') {
							command({
								id: data.name,
								label: data.shortCodes[0]
							});
						}
					}}
				/>
			{/if}
		</div>
	</DropdownMenu>
</div>
