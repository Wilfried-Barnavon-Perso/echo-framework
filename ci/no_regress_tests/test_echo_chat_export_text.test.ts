// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

import { describe, expect, it } from 'vitest';
import {
	BLOB_PLACEHOLDER,
	computeMenuWidthWithMargin,
	formatCodeBlock,
	formatMessageAsText,
	formatMessagesAsText,
	formatStructuredPayload,
	sanitizeJsonForExport
} from '../../16-docker-echo-webui/src/lib/utils/echo/chatExportText';

describe('chatExportText', () => {
	it('1. formate une conversation multi-tours avec function_call + sortie JSON indentée', () => {
		const rendered = formatMessagesAsText([
			{
				role: 'user',
				content: 'Quel temps fait-il à Paris ?'
			},
			{
				role: 'assistant',
				output: [
					{
						type: 'function_call',
						id: 'fc_1',
						call_id: 'call_weather_1',
						name: 'get_weather',
						arguments: JSON.stringify({ city: 'Paris', unit: 'metric' }),
						status: 'completed'
					},
					{
						type: 'function_call_output',
						id: 'fco_1',
						call_id: 'call_weather_1',
						output: JSON.stringify({ temp: 21, condition: 'sunny' })
					},
					{
						type: 'message',
						id: 'msg_1',
						role: 'assistant',
						content: [{ type: 'output_text', text: 'Il fait 21°C et ensoleillé à Paris.' }]
					}
				]
			}
		]);

		expect(rendered).toContain('### USER\nQuel temps fait-il à Paris ?');
		expect(rendered).toContain('### ASSISTANT\n#### Tool: get_weather');
		expect(rendered).toContain('**Input:**\n```json\n{\n  "city": "Paris",\n  "unit": "metric"\n}\n```');
		expect(rendered).toContain('**Output:**\n```json\n{\n  "temp": 21,\n  "condition": "sunny"\n}\n```');
		expect(rendered).toContain('Il fait 21°C et ensoleillé à Paris.');
	});

	it('2. formate une sortie texte non-JSON en bloc ```text', () => {
		const rendered = formatMessageAsText({
			role: 'assistant',
			output: [
				{
					type: 'function_call',
					id: 'fc_2',
					call_id: 'call_cmd_1',
					name: 'run_shell',
					arguments: { cmd: 'ls' }
				},
				{
					type: 'function_call_output',
					id: 'fco_2',
					call_id: 'call_cmd_1',
					output: 'Error: permission denied'
				}
			]
		});

		expect(rendered).toContain('**Output:**\n```text\nError: permission denied\n```');
	});

	it('3. masque les blobs (input_image, data-URI, clés binaires, image_generation_call, files)', () => {
		const longBase64 = 'A'.repeat(80);
		const dataUri = `data:image/png;base64,${longBase64}`;

		const rendered = formatMessageAsText({
			role: 'assistant',
			output: [
				{
					type: 'function_call',
					id: 'fc_img',
					call_id: 'call_img',
					name: 'inspect_media',
					arguments: { preview: dataUri, b64_json: longBase64 }
				},
				{
					type: 'function_call_output',
					id: 'fco_img',
					call_id: 'call_img',
					output: [
						{ type: 'input_image', image_url: dataUri },
						{
							type: 'input_text',
							text: JSON.stringify({
								thumbnail: dataUri,
								image_base64: longBase64,
								audio_base64: longBase64,
								short_ref: 'abc'
							})
						}
					],
					files: [
						{ name: 'photo.png', type: 'image/png', url: dataUri },
						{ name: 'report.pdf', type: 'application/pdf', url: 'https://example.local/report.pdf' }
					]
				},
				{
					type: 'image_generation_call',
					id: 'img_gen_1',
					result: longBase64
				}
			]
		});

		expect(rendered).not.toContain(longBase64);
		expect(rendered).not.toContain('data:image/png;base64,');
		expect(rendered).toContain(`"preview": "${BLOB_PLACEHOLDER}"`);
		expect(rendered).toContain(`"b64_json": "${BLOB_PLACEHOLDER}"`);
		expect(rendered).toContain(`"thumbnail": "${BLOB_PLACEHOLDER}"`);
		expect(rendered).toContain(`"image_base64": "${BLOB_PLACEHOLDER}"`);
		expect(rendered).toContain(`"audio_base64": "${BLOB_PLACEHOLDER}"`);
		expect(rendered).toContain('"short_ref": "abc"');
		expect(rendered).toContain('"name": "photo.png"');
		expect(rendered).toContain('"type": "image/png"');
		expect(rendered).toContain('"url": "https://example.local/report.pdf"');
		expect(rendered).toContain(BLOB_PLACEHOLDER);

		// Référence circulaire protégée
		const circular: Record<string, unknown> = { ok: true };
		circular.self = circular;
		expect(sanitizeJsonForExport(circular)).toEqual({ ok: true, self: '[circular]' });
	});

	it('4. exclut reasoning et les function_call hidden=true terminés mais conserve ceux en attente', () => {
		const rendered = formatMessageAsText({
			role: 'assistant',
			output: [
				{
					type: 'reasoning',
					id: 'rs_1',
					summary: [{ type: 'summary_text', text: 'secret reasoning trace' }]
				},
				{
					type: 'function_call',
					id: 'fc_hidden_done',
					call_id: 'call_hidden_done',
					name: 'internal_hidden',
					hidden: true,
					status: 'completed',
					arguments: { a: 1 }
				},
				{
					type: 'function_call_output',
					id: 'fco_hidden_done',
					call_id: 'call_hidden_done',
					output: JSON.stringify({ leak: 'must-not-appear' })
				},
				{
					type: 'function_call',
					id: 'fc_hidden_pending',
					call_id: 'call_hidden_pending',
					name: 'pending_approval_tool',
					hidden: true,
					status: 'pending',
					arguments: { action: 'deploy' }
				}
			]
		});

		expect(rendered).not.toContain('secret reasoning trace');
		expect(rendered).not.toContain('internal_hidden');
		expect(rendered).not.toContain('must-not-appear');
		expect(rendered).toContain('#### Tool: pending_approval_tool');
		expect(rendered).toContain('**Status:** pending');
	});

	it('5. préserve l’entrelacement chronologique texte -> outil 1 -> outil 2 -> texte final', () => {
		const rendered = formatMessageAsText({
			role: 'assistant',
			output: [
				{ type: 'message', id: 'm1', content: [{ type: 'output_text', text: 'Étape 0' }] },
				{ type: 'function_call', id: 'fc1', call_id: 'c1', name: 'tool_one', arguments: { step: 1 } },
				{ type: 'function_call_output', id: 'fo1', call_id: 'c1', output: 'res_one' },
				{ type: 'function_call', id: 'fc2', call_id: 'c2', name: 'tool_two', arguments: { step: 2 } },
				{ type: 'function_call_output', id: 'fo2', call_id: 'c2', output: 'res_two' },
				{ type: 'message', id: 'm2', content: [{ type: 'output_text', text: 'Étape finale' }] }
			]
		});

		const i0 = rendered.indexOf('Étape 0');
		const i1 = rendered.indexOf('#### Tool: tool_one');
		const i2 = rendered.indexOf('#### Tool: tool_two');
		const i3 = rendered.indexOf('Étape finale');

		expect(i0).toBeGreaterThanOrEqual(0);
		expect(i1).toBeGreaterThan(i0);
		expect(i2).toBeGreaterThan(i1);
		expect(i3).toBeGreaterThan(i2);
	});

	it('6. rend open_webui:code_interpreter et web_search_call hors blobs', () => {
		const dataUri = `data:image/jpeg;base64,${'B'.repeat(80)}`;
		const rendered = formatMessageAsText({
			role: 'assistant',
			output: [
				{
					type: 'open_webui:code_interpreter',
					id: 'ci_1',
					code: 'print(2 + 2)',
					outputs: { stdout: '4\n', preview: dataUri }
				},
				{
					type: 'web_search_call',
					id: 'ws_1',
					action: { query: 'echo framework' },
					results: [{ title: 'ECHO', url: 'https://example.local', thumbnail: dataUri }]
				}
			]
		});

		expect(rendered).toContain('#### Tool: code_interpreter');
		expect(rendered).toContain('**Input:**\n```python\nprint(2 + 2)\n```');
		expect(rendered).toContain('"stdout": "4\\n"');
		expect(rendered).toContain('#### Tool: web_search_call');
		expect(rendered).toContain('"query": "echo framework"');
		expect(rendered).toContain('"title": "ECHO"');
		expect(rendered).not.toContain('data:image/jpeg;base64,');
		expect(rendered).toContain(BLOB_PLACEHOLDER);
	});

	it('7. convertit les balises <details> legacy (reasoning supprimé, tool_calls + entités HTML)', () => {
		const dataUri = `data:image/png;base64,${'C'.repeat(80)}`;
		const rendered = formatMessageAsText({
			role: 'assistant',
			content: [
				'<details type="reasoning"><summary>Thought</summary>hidden chain</details>',
				'Avant.',
				`<details type="tool_calls" name="lookup" arguments="{&quot;q&quot;:&quot;a &lt; b &amp; c &gt; d&quot;}" result="{&quot;ok&quot;:true,&quot;img&quot;:&quot;${dataUri}&quot;}"><summary>lookup</summary></details>`,
				'Après.'
			].join('\n')
		});

		expect(rendered).not.toContain('hidden chain');
		expect(rendered).not.toContain('data:image/png;base64,');
		expect(rendered).toContain('Avant.');
		expect(rendered).toContain('#### Tool: lookup');
		expect(rendered).toContain('"q": "a < b & c > d"');
		expect(rendered).toContain('"ok": true');
		expect(rendered).toContain(`"img": "${BLOB_PLACEHOLDER}"`);
		expect(rendered).toContain('Après.');
	});

	it('8. protège la clôture Markdown avec au moins 4 backticks si le contenu contient ```', () => {
		const body = 'exemple:\n```js\nconsole.log(1);\n```';
		const block = formatCodeBlock('text', body);
		expect(block.startsWith('````text\n')).toBe(true);
		expect(block.endsWith('\n````')).toBe(true);

		const structured = formatStructuredPayload(body, true);
		expect(structured.startsWith('````text\n')).toBe(true);
		expect(structured.endsWith('\n````')).toBe(true);
	});

	it('9. calcule computeMenuWidthWithMargin (+10 %, plafonnement viewport, entrées invalides)', () => {
		expect(computeMenuWidthWithMargin(229, 1920)).toBe(252);
		expect(computeMenuWidthWithMargin(400, 320)).toBe(288);
		expect(computeMenuWidthWithMargin(0, 1920)).toBe(0);
		expect(computeMenuWidthWithMargin(-50, 1920)).toBe(0);
		expect(computeMenuWidthWithMargin(Number.NaN, 1920)).toBe(0);
	});
});
