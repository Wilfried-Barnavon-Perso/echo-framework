// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 6.62.6.1

export interface EchoPrintResult {
	success: boolean;
	timeout?: boolean;
	error?: string;
}

const PRINT_STYLE_ID = 'echo-print-isolation-css';
const SAFE_ID_SELECTOR_RE = /^#[A-Za-z0-9_-]+$/;
const PRINT_DELAY_MS = 3000;
const PRINT_TIMEOUT_MS = 60000;

export function printIsolatedElement(
	selector: string,
	notFoundMessage?: string
): Promise<EchoPrintResult> {
	if (!SAFE_ID_SELECTOR_RE.test(selector)) {
		return Promise.resolve({
			success: false,
			error: notFoundMessage || 'Target container not found'
		});
	}

	const target = document.querySelector<HTMLElement>(selector);
	if (!target) {
		return Promise.resolve({
			success: false,
			error: notFoundMessage || 'Target container not found'
		});
	}

	const existingStyle = document.getElementById(PRINT_STYLE_ID);
	if (existingStyle) {
		existingStyle.remove();
	}

	const styleEl = document.createElement('style');
	styleEl.id = PRINT_STYLE_ID;
	styleEl.textContent = `@media print {
	html, body.echo-printing { overflow: visible !important; height: auto !important; max-height: none !important; }
	body.echo-printing > *:not(.echo-print-ancestor):not(.echo-print-target) { display: none !important; }
	.echo-print-ancestor > *:not(.echo-print-ancestor):not(.echo-print-target) { display: none !important; }
	.echo-print-ancestor { display: block !important; position: static !important; overflow: visible !important; height: auto !important; max-height: none !important; width: 100% !important; max-width: none !important; min-width: 0 !important; content-visibility: visible !important; contain: none !important; background: transparent !important; padding: 0 !important; margin: 0 !important; border: none !important; box-shadow: none !important; transform: none !important; }
	.echo-print-target { display: block !important; position: static !important; width: 100% !important; max-width: none !important; min-width: 0 !important; content-visibility: visible !important; contain: none !important; height: auto !important; max-height: none !important; overflow: visible !important; padding: 0 !important; margin: 0 !important; }
	.echo-print-target > .w-0 { width: 100% !important; max-width: 100% !important; min-width: 0 !important; padding-left: 0 !important; }
	.echo-print-target * { overflow: visible !important; max-height: none !important; }
	.echo-print-target iframe { overflow: visible !important; max-height: none !important; }
	.echo-print-target .buttons, .echo-print-target .print\\:hidden, .echo-print-target [role="toolbar"] { display: none !important; }
	@page { margin: 15mm; }
}`;
	document.head.appendChild(styleEl);

	const ancestors: HTMLElement[] = [];
	let current = target.parentElement;
	while (current && current !== document.body) {
		current.classList.add('echo-print-ancestor');
		ancestors.push(current);
		current = current.parentElement;
	}
	document.body.classList.add('echo-printing');
	target.classList.add('echo-print-target');

	return new Promise<EchoPrintResult>((resolve) => {
		let resolved = false;
		let timeoutId: ReturnType<typeof setTimeout> | null = null;
		let printTimerId: ReturnType<typeof setTimeout> | null = null;

		const cleanup = (outcome: EchoPrintResult) => {
			if (resolved) return;
			resolved = true;

			if (timeoutId !== null) {
				clearTimeout(timeoutId);
				timeoutId = null;
			}
			if (printTimerId !== null) {
				clearTimeout(printTimerId);
				printTimerId = null;
			}

			window.removeEventListener('afterprint', onAfterPrint);
			document.body.classList.remove('echo-printing');
			target.classList.remove('echo-print-target');
			for (const ancestor of ancestors) {
				ancestor.classList.remove('echo-print-ancestor');
			}
			styleEl.remove();
			resolve(outcome);
		};

		const onAfterPrint = () => {
			cleanup({ success: true });
		};

		window.addEventListener('afterprint', onAfterPrint);

		timeoutId = setTimeout(() => {
			cleanup({ success: true, timeout: true });
		}, PRINT_TIMEOUT_MS);

		printTimerId = setTimeout(() => {
			try {
				window.print();
			} catch (err) {
				cleanup({
					success: false,
					error: err instanceof Error ? err.message : String(err)
				});
			}
		}, PRINT_DELAY_MS);
	});
}
