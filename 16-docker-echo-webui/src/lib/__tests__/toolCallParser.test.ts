// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { describe, expect, it } from 'vitest';
import {
	extractEchoErrorCode,
	groupConsecutiveDetails,
	isToolResultError,
	parseArguments,
	parseJSONString
} from '$lib/utils/toolCallParser';

describe('toolCallParser', () => {
	it('unwraps nested JSON strings safely including scalars', () => {
		expect(parseJSONString(JSON.stringify(JSON.stringify({ ok: true })))).toEqual({ ok: true });
		expect(parseJSONString('5')).toBe(5);
		expect(parseArguments('{"a":1}')).toEqual({ a: 1 });
		expect(parseArguments('[1,2]')).toBeNull();
	});

	it('detects tool result errors and extracts echoErrorCode', () => {
		expect(isToolResultError('Error: timeout')).toBe(true);
		expect(isToolResultError('Traceback (most recent call last)')).toBe(true);
		expect(isToolResultError({ status: 'failed' })).toBe(true);
		expect(isToolResultError({ success: false, message: 'denied' })).toBe(true);
		expect(isToolResultError({ status: 'ok', result: 42 })).toBe(false);

		const nested = JSON.stringify({ status: { status: 'error', error_code: 'ERR_SANDBOX_DENIED' } });
		expect(isToolResultError(nested)).toBe(true);
		expect(extractEchoErrorCode(nested)).toBe('ERR_SANDBOX_DENIED');
		expect(extractEchoErrorCode({ error_code: 'ERR_TIMEOUT' })).toBe('ERR_TIMEOUT');
	});

	it('groups consecutive detail tokens into single vs group entries', () => {
		const grouped = groupConsecutiveDetails([
			{ attributes: { type: 'tool_calls', id: '1' } },
			{ attributes: { type: 'reasoning' } },
			{ attributes: { type: 'other' } },
			{ attributes: { type: 'tool_calls', id: '2' } }
		]);
		expect(grouped).toHaveLength(3);
		expect(grouped[0].kind).toBe('group');
		expect(grouped[0].tokens).toHaveLength(2);
		expect(grouped[1].kind).toBe('single');
		expect(grouped[2].kind).toBe('single');
	});
});
