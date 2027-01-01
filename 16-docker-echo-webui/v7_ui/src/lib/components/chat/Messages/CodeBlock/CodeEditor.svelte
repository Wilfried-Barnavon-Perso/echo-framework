<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { onDestroy } from 'svelte';
	import { Compartment, EditorState } from '@codemirror/state';
	import { EditorView, basicSetup } from 'codemirror';
	import { LanguageDescription } from '@codemirror/language';
	import { languages } from '@codemirror/language-data';
	import { oneDark } from '@codemirror/theme-one-dark';
	import '$lib/utils/codemirror';

	let {
		value = $bindable(''),
		lang = '',
		readOnly = false,
		dark = false,
		className = 'min-h-40 w-full overflow-hidden rounded-lg border border-gray-200 dark:border-gray-800',
		onChange
	}: {
		value?: string;
		lang?: string;
		readOnly?: boolean;
		dark?: boolean;
		className?: string;
		onChange?: (next: string) => void;
	} = $props();

	let hostEl: HTMLDivElement | null = $state(null);
	let view: EditorView | null = null;
	const langCompartment = new Compartment();
	const readOnlyCompartment = new Compartment();
	const themeCompartment = new Compartment();

	function buildView(el: HTMLDivElement): void {
		view?.destroy();
		const state = EditorState.create({
			doc: value,
			extensions: [
				basicSetup,
				langCompartment.of([]),
				readOnlyCompartment.of(EditorState.readOnly.of(readOnly)),
				themeCompartment.of(dark ? oneDark : []),
				EditorView.updateListener.of((update) => {
					if (!update.docChanged) return;
					const next = update.state.doc.toString();
					if (next !== value) {
						value = next;
						onChange?.(next);
					}
				})
			]
		});
		view = new EditorView({ state, parent: el });
	}

	$effect(() => {
		if (!hostEl) return;
		if (!view) {
			buildView(hostEl);
		}
	});

	$effect(() => {
		if (!view) return;
		const current = view.state.doc.toString();
		if (value !== current) {
			view.dispatch({ changes: { from: 0, to: current.length, insert: value } });
		}
	});

	$effect(() => {
		if (!view) return;
		view.dispatch({ effects: readOnlyCompartment.reconfigure(EditorState.readOnly.of(readOnly)) });
	});

	$effect(() => {
		if (!view) return;
		view.dispatch({ effects: themeCompartment.reconfigure(dark ? oneDark : []) });
	});

	$effect(() => {
		if (!view || !lang) return;
		const desc =
			LanguageDescription.matchLanguageName(languages, lang, true) ??
			LanguageDescription.matchFilename(languages, `file.${lang}`);
		if (!desc) return;
		let cancelled = false;
		void desc.load().then((support) => {
			if (cancelled || !view) return;
			view.dispatch({ effects: langCompartment.reconfigure(support) });
		});
		return () => {
			cancelled = true;
		};
	});

	onDestroy(() => {
		view?.destroy();
		view = null;
	});
</script>

<div bind:this={hostEl} class={className}></div>
