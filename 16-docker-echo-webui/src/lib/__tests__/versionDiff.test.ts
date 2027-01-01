// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { describe, expect, it } from 'vitest';
import { computeVersionDiff } from '$lib/utils/versionDiff';

describe('computeVersionDiff', () => {
	it('returns empty list for two empty strings', () => {
		expect(computeVersionDiff('', '')).toEqual([]);
	});

	it('marks all lines as equal when texts are identical', () => {
		const diff = computeVersionDiff('line 1\nline 2', 'line 1\nline 2');
		expect(diff).toEqual([
			{ kind: 'equal', text: 'line 1', oldLine: 1, newLine: 1 },
			{ kind: 'equal', text: 'line 2', oldLine: 2, newLine: 2 }
		]);
	});

	it('detects added lines from empty text', () => {
		const diff = computeVersionDiff('', 'alpha\nbeta');
		expect(diff).toEqual([
			{ kind: 'added', text: 'alpha', oldLine: null, newLine: 1 },
			{ kind: 'added', text: 'beta', oldLine: null, newLine: 2 }
		]);
	});

	it('detects removed lines to empty text', () => {
		const diff = computeVersionDiff('alpha\nbeta', '');
		expect(diff).toEqual([
			{ kind: 'removed', text: 'alpha', oldLine: 1, newLine: null },
			{ kind: 'removed', text: 'beta', oldLine: 2, newLine: null }
		]);
	});

	it('detects inline replacement preserving surrounding context', () => {
		const diff = computeVersionDiff('a\nb\nc\nd', 'a\nB\nB2\nc\nd');
		expect(diff.map((d) => [d.kind, d.text])).toEqual([
			['equal', 'a'],
			['removed', 'b'],
			['added', 'B'],
			['added', 'B2'],
			['equal', 'c'],
			['equal', 'd']
		]);
	});

	it('normalizes CRLF line endings', () => {
		const diff = computeVersionDiff('one\r\ntwo', 'one\ntwo');
		expect(diff.every((d) => d.kind === 'equal')).toBe(true);
	});
});
