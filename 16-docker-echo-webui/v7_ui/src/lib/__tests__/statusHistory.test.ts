// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { describe, expect, it } from 'vitest';
import { filterVisibleStatusHistory } from '$lib/utils/toolCallParser';

describe('filterVisibleStatusHistory', () => {
	it('separates major, error, and active running entries', () => {
		const res = filterVisibleStatusHistory(
			[
				{ kind: 'major', description: 'Started' },
				{ kind: 'error', description: 'Retry warning' },
				{ kind: 'running', description: 'Working...' },
				{ kind: 'major', description: 'Hidden', hidden: true }
			],
			false
		);
		expect(res.majorEntries).toHaveLength(1);
		expect(res.errorEntries).toHaveLength(1);
		expect(res.runningEntry?.description).toBe('Working...');
		expect(res.durableCount).toBe(2);
		expect(res.timelineEntries.map((e) => e.kind)).toEqual(['major', 'error', 'running']);
	});

	it('purges running entries on running_clear', () => {
		const res = filterVisibleStatusHistory(
			[
				{ kind: 'running', description: 'Step 1' },
				{ kind: 'running_clear' },
				{ kind: 'major', description: 'Saved' }
			],
			false
		);
		expect(res.runningEntry).toBeNull();
		expect(res.timelineEntries.map((e) => e.description)).toEqual(['Saved']);
	});

	it('purges running entries when messageDone is true', () => {
		const res = filterVisibleStatusHistory(
			[
				{ kind: 'major', description: 'Init' },
				{ kind: 'running', description: 'Stale spinner' }
			],
			true
		);
		expect(res.runningEntry).toBeNull();
		expect(res.visibleEntries.map((e) => e.kind)).toEqual(['major']);
		expect(res.headerStatus?.description).toBe('Init');
	});
});
