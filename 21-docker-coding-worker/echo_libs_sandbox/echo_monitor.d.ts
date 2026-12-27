// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
/**
 * ================================================================================
 * MODULE : ECHO - ECHO MONITOR (TypeScript declarations)
 * VERSION : 6.68.33.1
 * ================================================================================
 */

declare module 'echo_monitor' {
    export interface ExposeAppOptions {
        target?: string | number | null;
        title?: string;
        width?: string;
        height?: string;
        window_id?: string;
        health_path?: string;
        wait_timeout?: number;
        block?: boolean;
    }

    export function display(
        htmlContent: string,
        title?: string,
        width?: string,
        height?: string,
        window_id?: string
    ): void;

    export function is_window_closed(window_id?: string): boolean;

    export function wait_until_closed(window_id?: string): Promise<void>;

    export function get_app_uds(): string;

    export function get_app_port(): number;

    export function expose_app(options?: ExposeAppOptions): Promise<string>;
    export function expose_app(
        target?: string | number | null,
        title?: string,
        width?: string,
        height?: string,
        window_id?: string,
        health_path?: string,
        wait_timeout?: number,
        block?: boolean
    ): Promise<string>;

    export function send_ipc_frame(
        meta: Record<string, unknown>,
        binary?: Buffer | Uint8Array | ArrayBuffer | null
    ): void;
}
