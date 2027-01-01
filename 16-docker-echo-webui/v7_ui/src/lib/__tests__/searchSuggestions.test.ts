// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { describe, expect, it } from 'vitest';
import {
	SEARCH_OPERATORS,
	getSearchSuggestions,
	parseSearchQuery
} from '$lib/utils/searchSuggestions';

describe('searchSuggestions parser & autocomplete', () => {
	it('exposes the 5 sovereign operators without note', () => {
		expect(SEARCH_OPERATORS).toEqual(['tag', 'folder', 'pinned', 'shared', 'archived']);
		expect((SEARCH_OPERATORS as readonly string[]).includes('note')).toBe(false);
	});

	it('parses operators and preserves free text', () => {
		const parsed = parseSearchQuery(
			'tag:dev folder:"My Work" pinned:true shared:false archived:1 hello world'
		);
		expect(parsed).toEqual({
			text: 'hello world',
			tags: ['dev'],
			folders: ['My Work'],
			pinned: true,
			shared: false,
			archived: true
		});
	});

	it('keeps unknown operators like note:foo as literal text', () => {
		const parsed = parseSearchQuery('note:foo bar');
		expect(parsed.text).toBe('note:foo bar');
	});

	it('suggests operators and matching tag/folder/boolean values', () => {
		expect(getSearchSuggestions('pi').map((s) => s.token)).toEqual(['pinned:']);
		expect(getSearchSuggestions('tag:de', { tags: ['dev', 'design', 'ops'] }).map((s) => s.token)).toEqual([
			'tag:dev',
			'tag:design'
		]);
		expect(getSearchSuggestions('folder:my', { folders: ['My Work', 'Other'] }).map((s) => s.token)).toEqual([
			'folder:"My Work"'
		]);
		expect(getSearchSuggestions('archived:t').map((s) => s.token)).toEqual(['archived:true']);
		expect(getSearchSuggestions('note:')).toEqual([]);
	});
});
