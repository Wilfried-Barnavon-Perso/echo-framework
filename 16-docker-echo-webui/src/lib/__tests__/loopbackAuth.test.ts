// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { describe, expect, it } from 'vitest';
import {
	isValidSessionUuid,
	sanitizeRelativeRedirect,
	validateLoopbackRedirectUri
} from '$lib/utils';

describe('v7_ui loopback auth guards', () => {
	it('accepts valid session UUIDs and rejects malformed identifiers', () => {
		expect(isValidSessionUuid('123e4567-e89b-12d3-a456-426614174000')).toBe(true);
		expect(isValidSessionUuid('not-a-uuid')).toBe(false);
		expect(isValidSessionUuid('../admin')).toBe(false);
		expect(isValidSessionUuid('')).toBe(false);
	});

	it('allows only http://127.0.0.1 loopback redirects', () => {
		expect(validateLoopbackRedirectUri('http://127.0.0.1:4321/callback?code=ok')?.hostname).toBe(
			'127.0.0.1'
		);
		expect(validateLoopbackRedirectUri('https://127.0.0.1:4321/callback')).toBeNull();
		expect(validateLoopbackRedirectUri('http://localhost:4321/callback')).toBeNull();
		expect(validateLoopbackRedirectUri('http://127.0.0.2:4321/callback')).toBeNull();
		expect(validateLoopbackRedirectUri('https://evil.example/cb')).toBeNull();
		expect(validateLoopbackRedirectUri('javascript:alert(1)')).toBeNull();
	});

	it('sanitizes relative redirect paths against open redirects', () => {
		expect(sanitizeRelativeRedirect('/auth/sessions/123')).toBe('/auth/sessions/123');
		expect(sanitizeRelativeRedirect('//evil.example')).toBe('/');
		expect(sanitizeRelativeRedirect('https://evil.example')).toBe('/');
		expect(sanitizeRelativeRedirect('/\\evil')).toBe('/');
		expect(sanitizeRelativeRedirect(null)).toBe('/');
	});
});
