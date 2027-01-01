<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { onDestroy } from 'svelte';
	import { AppBridge, PostMessageTransport } from '@modelcontextprotocol/ext-apps/app-bridge';
	import { ECHO_IFRAME_SANDBOX, WEBUI_VERSION } from '$lib/constants';
	import { getEchoToken } from '$lib/apis/echo';
	import { invokeMcpAppRpc } from '$lib/apis/embeds';
	import { injectCsp } from '$lib/utils/csp';
	import Loader from '$lib/components/common/Loader.svelte';

	export interface MCPAppEmbed {
		type: 'mcp_app';
		server_id: string;
		tool_name: string;
		binding: string;
		arguments: Record<string, unknown>;
		result: Record<string, unknown>;
	}

	let {
		app,
		title = 'MCP App'
	}: {
		app: MCPAppEmbed;
		title?: string;
	} = $props();

	let iframeEl: HTMLIFrameElement | null = $state(null);
	let bridge: AppBridge | null = null;
	let closing = false;
	let loading = $state(true);
	let errorMsg = $state('');
	let srcdocHtml = $state('');
	let iframeHeight = $state(320);

	let pendingConfirm = $state<{
		title: string;
		detail: string;
		resolve: (accepted: boolean) => void;
	} | null>(null);

	function resolveServerId(rawId: string): string {
		return rawId.startsWith('server:mcp:') ? rawId : `server:mcp:${rawId}`;
	}

	function askConfirmation(confirmTitle: string, detail: string): Promise<boolean> {
		return new Promise((resolve) => {
			pendingConfirm = { title: confirmTitle, detail, resolve };
		});
	}

	function answerConfirmation(accepted: boolean): void {
		const current = pendingConfirm;
		pendingConfirm = null;
		current?.resolve(accepted);
	}

	async function rpc(method: string, params: Record<string, unknown>) {
		if (closing) throw new Error('MCP App closed');
		return invokeMcpAppRpc<Record<string, unknown>>(getEchoToken(), resolveServerId(app.server_id), {
			tool_name: app.tool_name,
			binding: app.binding,
			method,
			params
		});
	}

	async function teardownBridge(): Promise<void> {
		if (bridge) {
			try {
				await bridge.close();
			} catch {
				// Ignorer les erreurs de fermeture de transport
			}
			bridge = null;
		}
	}

	async function bootstrapApp(): Promise<void> {
		loading = true;
		errorMsg = '';
		try {
			const res = await rpc('ui/resource/read', { tool_name: app.tool_name });
			if (closing) return;
			const html = typeof res?.html === 'string' ? res.html : typeof res?.text === 'string' ? res.text : '';
			const csp = typeof res?.csp === 'string' ? res.csp : "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: https:;";
			if (!html) {
				throw new Error('MCP App returned empty HTML resource');
			}
			srcdocHtml = injectCsp(html, csp);
		} catch (err) {
			if (!closing) {
				errorMsg = err instanceof Error ? err.message : 'Unable to load MCP App';
				loading = false;
			}
		}
	}

	async function connectBridge(): Promise<void> {
		if (!iframeEl?.contentWindow || closing) return;
		await teardownBridge();

		const nextBridge = new AppBridge(
			null,
			{ name: 'ECHO-UI', version: WEBUI_VERSION },
			{
				openLinks: {},
				serverTools: {}
			}
		);

		nextBridge.onsizechange = ({ height }) => {
			if (typeof height === 'number' && Number.isFinite(height)) {
				iframeHeight = Math.max(80, Math.min(height, 2400));
			}
		};

		nextBridge.onopenlink = async ({ url }) => {
			if (!url || !/^https?:\/\//i.test(url)) return { isError: true };
			const ok = await askConfirmation('Open external link?', url);
			if (!ok) return { isError: true };
			window.open(url, '_blank', 'noopener,noreferrer');
			return {};
		};

		nextBridge.oncalltool = async (params) => {
			const ok = await askConfirmation(`Run tool "${params.name}"?`, JSON.stringify(params.arguments ?? {}));
			if (!ok) {
				return { isError: true, content: [{ type: 'text', text: 'Cancelled by user' }] };
			}
			try {
				const result = await rpc('tools/call', {
					name: params.name,
					arguments: params.arguments ?? {}
				});
				return result as never;
			} catch (err) {
				return {
					isError: true,
					content: [{ type: 'text', text: err instanceof Error ? err.message : 'Tool call failed' }]
				};
			}
		};

		nextBridge.oninitialized = () => {
			loading = false;
			void nextBridge.sendToolInput({ arguments: app.arguments ?? {} });
			void nextBridge.sendToolResult(app.result as never);
		};

		bridge = nextBridge;
		await nextBridge.connect(new PostMessageTransport(iframeEl.contentWindow, iframeEl.contentWindow));
	}

	$effect(() => {
		if (!app?.server_id || !app?.tool_name) return;
		void bootstrapApp();
	});

	onDestroy(() => {
		closing = true;
		if (pendingConfirm) {
			pendingConfirm.resolve(false);
			pendingConfirm = null;
		}
		void teardownBridge();
	});
</script>

<div class="relative my-2 overflow-hidden rounded-lg border border-gray-200 bg-white dark:border-gray-800 dark:bg-gray-950">
	{#if errorMsg}
		<div class="px-3 py-2 text-xs text-red-700 dark:text-red-300">{errorMsg}</div>
	{:else}
		{#if loading}
			<div class="flex items-center justify-center p-4">
				<Loader size="sm" label={title} />
			</div>
		{/if}
		{#if srcdocHtml}
			<iframe
				bind:this={iframeEl}
				{title}
				sandbox={ECHO_IFRAME_SANDBOX}
				srcdoc={srcdocHtml}
				referrerpolicy="no-referrer"
				style="height: {iframeHeight}px"
				class="w-full border-0 {loading ? 'invisible h-0' : ''}"
				onload={() => void connectBridge()}
			></iframe>
		{/if}
	{/if}

	{#if pendingConfirm}
		<div class="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4">
			<div class="w-full max-w-md rounded-xl border border-gray-200 bg-white p-4 shadow-xl dark:border-gray-800 dark:bg-gray-900">
				<h4 class="text-sm font-semibold text-gray-900 dark:text-gray-100">{pendingConfirm.title}</h4>
				<p class="mt-2 break-all text-xs text-gray-600 dark:text-gray-300">{pendingConfirm.detail}</p>
				<div class="mt-4 flex justify-end gap-2">
					<button
						type="button"
						class="rounded-lg border border-gray-300 px-3 py-1.5 text-xs font-medium text-gray-700 hover:bg-gray-100 dark:border-gray-700 dark:text-gray-200 dark:hover:bg-gray-800"
						onclick={() => answerConfirmation(false)}
					>
						Cancel
					</button>
					<button
						type="button"
						class="rounded-lg bg-indigo-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-indigo-700"
						onclick={() => answerConfirmation(true)}
					>
						Confirm
					</button>
				</div>
			</div>
		</div>
	{/if}
</div>
