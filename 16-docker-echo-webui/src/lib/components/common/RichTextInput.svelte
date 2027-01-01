<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { onDestroy, onMount } from 'svelte';
	import { Editor, mergeAttributes } from '@tiptap/core';
	import StarterKit from '@tiptap/starter-kit';
	import { TableKit } from '@tiptap/extension-table';
	import { ListKit } from '@tiptap/extension-list';
	import { CharacterCount, Placeholder } from '@tiptap/extensions';
	import Typography from '@tiptap/extension-typography';
	import Highlight from '@tiptap/extension-highlight';
	import CodeBlockLowlight from '@tiptap/extension-code-block-lowlight';
	import TiptapImage from '@tiptap/extension-image';
	import Mention from '@tiptap/extension-mention';
	import { common, createLowlight } from 'lowlight';
	import { htmlToEchoMarkdown } from '$lib/utils/editorJson';

	const lowlight = createLowlight(common);

	const EchoMention = Mention.extend({
		addAttributes() {
			return {
				id: {
					default: null,
					parseHTML: (el: HTMLElement) => el.getAttribute('data-id'),
					renderHTML: (attrs: { id?: string | null }) =>
						attrs.id ? { 'data-id': attrs.id } : {}
				},
				label: {
					default: null,
					parseHTML: (el: HTMLElement) => el.getAttribute('data-label'),
					renderHTML: (attrs: { label?: string | null }) =>
						attrs.label ? { 'data-label': attrs.label } : {}
				},
				mentionSuggestionChar: {
					default: '@',
					parseHTML: (el: HTMLElement) => el.getAttribute('data-mention-suggestion-char') || '@',
					renderHTML: (attrs: { mentionSuggestionChar?: string }) => ({
						'data-mention-suggestion-char': attrs.mentionSuggestionChar || '@'
					})
				}
			};
		},
		renderHTML({ node, HTMLAttributes }) {
			const ch = node.attrs.mentionSuggestionChar || '@';
			const display = node.attrs.label || node.attrs.id || '';
			return [
				'span',
				mergeAttributes({ 'data-type': 'mention', class: 'echo-mention' }, HTMLAttributes),
				`${ch}${display}`
			];
		}
	});

	let {
		id = 'echo-richtext-input',
		name = 'echo-richtext-input',
		value = '',
		placeholder = '',
		editable = true,
		richText = true,
		messageInput = false,
		showFormattingToolbar = false,
		floatingMenuPlacement = 'top-start',
		shiftEnter = true,
		className = '',
		maxCharacters = 0,
		onChange,
		onKeydown,
		onPaste,
		onSubmit
	}: {
		id?: string;
		name?: string;
		value?: string;
		placeholder?: string;
		editable?: boolean;
		richText?: boolean;
		messageInput?: boolean;
		showFormattingToolbar?: boolean;
		floatingMenuPlacement?: string;
		shiftEnter?: boolean;
		className?: string;
		maxCharacters?: number;
		onChange?: (payload: { html: string; md: string; json: unknown }) => void;
		onKeydown?: (event: KeyboardEvent) => void;
		onPaste?: (event: ClipboardEvent) => void;
		onSubmit?: () => void;
	} = $props();

	let editorEl = $state<HTMLDivElement | null>(null);
	let textareaEl = $state<HTMLTextAreaElement | null>(null);
	let editor = $state.raw<Editor | null>(null);
	let plainText = $state('');
	let lastEmittedMd = '';

	$effect(() => {
		plainText = value ?? '';
	});

	$effect(() => {
		if (editor && editor.isEditable !== editable) {
			editor.setEditable(editable);
		}
	});

	$effect(() => {
		if (!editor) return;
		const nextVal = value ?? '';
		if (nextVal !== lastEmittedMd) {
			lastEmittedMd = nextVal;
			if (nextVal === '') {
				editor.commands.clearContent(false);
			} else if (editor.getText().trim() !== nextVal.trim()) {
				editor.commands.setContent(textToHtml(nextVal), { emitUpdate: false });
			}
		}
	});

	function escapeHtml(text: string): string {
		return text
			.replace(/&/g, '&amp;')
			.replace(/</g, '&lt;')
			.replace(/>/g, '&gt;');
	}

	function textToHtml(text: string): string {
		if (!text) return '';
		const lines = text.split('\n');
		return lines.map((line) => `<p>${escapeHtml(line)}</p>`).join('');
	}

	export function setText(text: string): void {
		const next = text ?? '';
		lastEmittedMd = next;
		plainText = next;
		if (editor && !editor.isDestroyed) {
			if (!next) {
				editor.commands.clearContent(false);
			} else {
				editor.commands.setContent(textToHtml(next), { emitUpdate: false });
			}
		}
	}

	export function focus(options?: FocusOptions): void {
		if (richText && editor && !editor.isDestroyed) {
			editor.commands.focus('end');
			return;
		}
		textareaEl?.focus(options);
	}

	export function insertText(text: string): void {
		if (richText && editor && !editor.isDestroyed) {
			editor.chain().focus().insertContent(text).run();
			return;
		}
		plainText = `${plainText}${text}`;
		onChange?.({ html: '', md: plainText, json: null });
	}

	export function insertMention(item: {
		id: string;
		label: string;
		char?: string;
	}): void {
		if (richText && editor && !editor.isDestroyed) {
			editor
				.chain()
				.focus()
				.insertContent([
					{
						type: 'mention',
						attrs: {
							id: item.id,
							label: item.label,
							mentionSuggestionChar: item.char ?? '@'
						}
					},
					{ type: 'text', text: ' ' }
				])
				.run();
			return;
		}
		const ch = item.char ?? '@';
		const formatted = item.label && !item.id.includes('|') ? `${item.id}|${item.label}` : item.id;
		insertText(`<${ch}${formatted}> `);
	}

	function handlePlainKeydown(event: KeyboardEvent) {
		onKeydown?.(event);
		if (event.defaultPrevented || event.isComposing) return;
		if (messageInput && event.key === 'Enter' && shiftEnter && !event.shiftKey) {
			event.preventDefault();
			onSubmit?.();
		}
	}

	function handlePlainInput(event: Event) {
		const target = event.currentTarget as HTMLTextAreaElement;
		plainText = target.value;
		lastEmittedMd = plainText;
		onChange?.({ html: '', md: plainText, json: null });
	}

	onMount(() => {
		if (!richText || !editorEl) return;
		editor = new Editor({
			element: editorEl,
			editable,
			content: value ? textToHtml(value) : '',
			extensions: [
				StarterKit.configure({
					codeBlock: false,
					bulletList: false,
					orderedList: false,
					listItem: false,
					listKeymap: false
				}),
				TableKit.configure({ table: { resizable: false } }),
				ListKit,
				Placeholder.configure({ placeholder }),
				CharacterCount.configure({ limit: maxCharacters > 0 ? maxCharacters : undefined }),
				Typography,
				Highlight,
				CodeBlockLowlight.configure({ lowlight }),
				TiptapImage.configure({ inline: true, allowBase64: true }),
				EchoMention
			],
			editorProps: {
				attributes: {
					id,
					'data-name': name,
					'data-floating-placement': floatingMenuPlacement,
					class:
						'prose prose-sm dark:prose-invert max-w-none outline-hidden focus:outline-hidden min-h-[1.5rem]'
				},
				handleKeyDown: (_view, event) => {
					onKeydown?.(event);
					if (event.defaultPrevented) return true;
					if (messageInput && event.key === 'Enter' && !event.isComposing && shiftEnter && !event.shiftKey) {
						event.preventDefault();
						onSubmit?.();
						return true;
					}
					return false;
				},
				handlePaste: (_view, event) => {
					onPaste?.(event);
					return event.defaultPrevented;
				}
			},
			onUpdate: ({ editor: current }) => {
				const html = current.getHTML();
				const md = htmlToEchoMarkdown(html);
				lastEmittedMd = md;
				onChange?.({ html, md, json: current.getJSON() });
			}
		});
	});

	onDestroy(() => {
		editor?.destroy();
		editor = null;
	});
</script>

<div class="w-full {className}">
	{#if richText && showFormattingToolbar && editor}
		<div class="mb-1 flex flex-wrap items-center gap-1 border-b border-gray-200/70 pb-1 text-xs dark:border-gray-700/70">
			<button type="button" onclick={() => editor?.chain().focus().toggleBold().run()} class="rounded px-1.5 py-0.5 font-semibold hover:bg-gray-100 dark:hover:bg-gray-800">B</button>
			<button type="button" onclick={() => editor?.chain().focus().toggleItalic().run()} class="rounded px-1.5 py-0.5 italic hover:bg-gray-100 dark:hover:bg-gray-800">I</button>
			<button type="button" onclick={() => editor?.chain().focus().toggleCode().run()} class="rounded px-1.5 py-0.5 font-mono hover:bg-gray-100 dark:hover:bg-gray-800">&lt;/&gt;</button>
			<button type="button" onclick={() => editor?.chain().focus().toggleBulletList().run()} class="rounded px-1.5 py-0.5 hover:bg-gray-100 dark:hover:bg-gray-800">•</button>
		</div>
	{/if}

	{#if richText}
		<div bind:this={editorEl} class="echo-tiptap-editor w-full text-sm text-gray-900 dark:text-gray-100"></div>
	{:else}
		<textarea
			bind:this={textareaEl}
			{id}
			{name}
			value={plainText}
			{placeholder}
			disabled={!editable}
			rows="1"
			oninput={handlePlainInput}
			onkeydown={handlePlainKeydown}
			onpaste={(e) => onPaste?.(e)}
			class="w-full resize-none bg-transparent text-sm text-gray-900 outline-hidden placeholder:text-gray-400 disabled:opacity-50 dark:text-gray-100"
		></textarea>
	{/if}
</div>

<style>
	.echo-tiptap-editor :global(p.is-editor-empty:first-child::before) {
		color: rgb(156 163 175);
		content: attr(data-placeholder);
		float: left;
		height: 0;
		pointer-events: none;
	}
	.echo-tiptap-editor :global(.echo-mention) {
		border-radius: 0.375rem;
		background-color: rgb(99 102 241 / 0.14);
		color: rgb(79 70 229);
		padding: 0.05rem 0.3rem;
		font-weight: 500;
	}
	:global(.dark) .echo-tiptap-editor :global(.echo-mention) {
		background-color: rgb(129 140 248 / 0.22);
		color: rgb(199 210 254);
	}
</style>
