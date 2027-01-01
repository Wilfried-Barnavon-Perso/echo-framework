// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

export interface ElicitationOption {
	const: string;
	title?: string;
}

export interface ElicitationFieldSchema {
	name: string;
	type: 'string' | 'number' | 'integer' | 'boolean' | 'array' | string;
	title?: string;
	description?: string;
	default?: unknown;
	required: boolean;
	format?: string;
	minLength?: number;
	maxLength?: number;
	minimum?: number;
	maximum?: number;
	minItems?: number;
	maxItems?: number;
	options: ElicitationOption[];
	supported: boolean;
}

export interface NormalizedElicitationSchema {
	fields: ElicitationFieldSchema[];
	required: string[];
	supported: boolean;
}

function extractOptions(raw: Record<string, any> | null | undefined): ElicitationOption[] {
	if (!raw || typeof raw !== 'object') return [];
	if (Array.isArray(raw.enum)) {
		return raw.enum.map((val, idx) => ({
			const: String(val),
			title: Array.isArray(raw.enumNames) && raw.enumNames[idx] !== undefined ? String(raw.enumNames[idx]) : String(val)
		}));
	}
	const list = Array.isArray(raw.oneOf) ? raw.oneOf : Array.isArray(raw.anyOf) ? raw.anyOf : [];
	return list
		.filter((entry) => entry && typeof entry === 'object' && entry.const !== undefined)
		.map((entry) => ({
			const: String(entry.const),
			title: entry.title !== undefined ? String(entry.title) : String(entry.const)
		}));
}

export function normalizeElicitationSchema(rawSchema: Record<string, any> | null | undefined): NormalizedElicitationSchema {
	const props = rawSchema?.properties && typeof rawSchema.properties === 'object' ? rawSchema.properties : {};
	const required = Array.isArray(rawSchema?.required) ? rawSchema!.required.map(String) : [];

	const fields: ElicitationFieldSchema[] = Object.entries(props).map(([name, raw]) => {
		const field = (raw && typeof raw === 'object' ? raw : {}) as Record<string, any>;
		const type = String(field.type ?? 'string');
		const options = type === 'array' ? extractOptions(field.items) : extractOptions(field);
		const supported =
			type === 'array'
				? options.length > 0
				: ['string', 'number', 'integer', 'boolean'].includes(type);
		return {
			name,
			type,
			title: typeof field.title === 'string' ? field.title : undefined,
			description: typeof field.description === 'string' ? field.description : undefined,
			default: field.default,
			required: required.includes(name),
			format: typeof field.format === 'string' ? field.format : undefined,
			minLength: typeof field.minLength === 'number' ? field.minLength : undefined,
			maxLength: typeof field.maxLength === 'number' ? field.maxLength : undefined,
			minimum: typeof field.minimum === 'number' ? field.minimum : undefined,
			maximum: typeof field.maximum === 'number' ? field.maximum : undefined,
			minItems: typeof field.minItems === 'number' ? field.minItems : undefined,
			maxItems: typeof field.maxItems === 'number' ? field.maxItems : undefined,
			options,
			supported
		};
	});

	return {
		fields,
		required,
		supported: fields.every((f) => f.supported)
	};
}

export function buildDefaultElicitationValues(fields: ElicitationFieldSchema[]): Record<string, unknown> {
	const values: Record<string, unknown> = {};
	for (const field of fields) {
		if (field.default !== undefined) {
			values[field.name] = Array.isArray(field.default) ? [...field.default] : field.default;
		} else if (field.type === 'array') {
			values[field.name] = [];
		} else {
			values[field.name] = undefined;
		}
	}
	return values;
}

export function validateElicitationValues(
	fields: ElicitationFieldSchema[],
	values: Record<string, unknown>
): string | null {
	for (const field of fields) {
		const value = values[field.name];
		const label = field.title ?? field.name;
		if (field.required) {
			const missing =
				value === undefined ||
				value === null ||
				(typeof value === 'string' && value.trim() === '') ||
				(Array.isArray(value) && value.length === 0);
			if (missing) return `${label}: required`;
		}
		if (value === undefined || value === null) continue;
		if (field.type === 'array' && Array.isArray(value)) {
			if (field.minItems !== undefined && value.length < field.minItems) return `${label}: min ${field.minItems}`;
			if (field.maxItems !== undefined && value.length > field.maxItems) return `${label}: max ${field.maxItems}`;
		}
		if (field.type === 'string' && typeof value === 'string') {
			if (field.minLength !== undefined && value.length < field.minLength) return `${label}: min ${field.minLength}`;
			if (field.maxLength !== undefined && value.length > field.maxLength) return `${label}: max ${field.maxLength}`;
		}
		if ((field.type === 'number' || field.type === 'integer') && value !== '') {
			const num = Number(value);
			if (Number.isNaN(num)) return `${label}: invalid number`;
			if (field.type === 'integer' && !Number.isInteger(num)) return `${label}: integer required`;
			if (field.minimum !== undefined && num < field.minimum) return `${label}: min ${field.minimum}`;
			if (field.maximum !== undefined && num > field.maximum) return `${label}: max ${field.maximum}`;
		}
	}
	return null;
}
