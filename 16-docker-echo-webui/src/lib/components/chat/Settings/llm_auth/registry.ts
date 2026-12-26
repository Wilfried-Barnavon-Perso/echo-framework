// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 6.68.22.1
import type { ComponentType, SvelteComponent } from 'svelte';
import type { EngineStatusItem } from '$lib/apis/echo/llm_auth';

import PkceSshAuth from './PkceSshAuth.svelte';
import SecretFieldsAuth from './SecretFieldsAuth.svelte';

/**
 * Surcharges explicites prioritaires par identifiant technique moteur.
 */
export const ENGINE_AUTH_OVERRIDES: Record<string, ComponentType<SvelteComponent<any>>> = {};

/**
 * Registre générique associant un mode d'authentification déclaratif à son composant UI.
 */
export const AUTH_MODE_COMPONENTS: Record<string, ComponentType<SvelteComponent<any>>> = {
	pkce_ssh: PkceSshAuth,
	oauth2_pkce: PkceSshAuth,
	secret_slots: SecretFieldsAuth,
	endpoint_bearer: SecretFieldsAuth
};

/**
 * Résout le composant d'authentification pour un moteur donné (override prioritaire puis mode).
 */
export const resolveAuthComponent = (
	engine: EngineStatusItem
): ComponentType<SvelteComponent<any>> | null => {
	if (!engine.auth_schema) return null;
	return ENGINE_AUTH_OVERRIDES[engine.engine_id] ?? AUTH_MODE_COMPONENTS[engine.auth_schema.mode] ?? null;
};
