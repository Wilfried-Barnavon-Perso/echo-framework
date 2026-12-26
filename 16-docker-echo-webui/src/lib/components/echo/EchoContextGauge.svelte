<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 6.68.27.1 -->
<script lang="ts">
  import { onMount, onDestroy, getContext } from "svelte";
  import type { Writable } from "svelte/store";
  import type { i18n as i18nType } from "i18next";
  import {
    computeClampedPopoverStyle,
    echoActiveModel,
    echoCompactionStatus,
    echoContextGauge,
    echoEffectiveBindings,
    echoLlmCatalogVersion,
    echoPricingRates,
    getEchoModelBadge,
    loadEchoPricingRates,
  } from "$lib/stores/echo";
  import { settings } from "$lib/stores";
  import { formatUsdAsCurrency } from "$lib/utils/echo/currency";
  import { getEchoToken, getEchoWmChatSnapshot } from "$lib/apis/echo";

  export let chatId: string = "";

  const i18n: Writable<i18nType> = getContext("i18n");

  let showPopover = false;
  let popoverStyle = "";
  let containerRef: HTMLDivElement | null = null;
  let mounted = false;
  let currentChatId = "__init__";
  let lastCatalogVersion = 0;
  let isRefreshing = false;
  let activeForceRefreshes = 0;
  let refreshSeq = 0;
  let clickTimer: ReturnType<typeof setTimeout> | null = null;

  const DEFAULT_MAX_TOKENS = 1048576;
  const RING_RADIUS = 7;
  const RING_CIRCUMFERENCE = 2 * Math.PI * RING_RADIUS;

  const refreshStats = async (cid: string, forceRefresh: boolean = false) => {
    const token = getEchoToken();
    if (!token) return;
    const seq = ++refreshSeq;
    if (forceRefresh) {
      activeForceRefreshes += 1;
      isRefreshing = true;
    }
    try {
      const res = await getEchoWmChatSnapshot(
        token,
        cid || "_new",
        forceRefresh,
      );
      if (seq !== refreshSeq || cid !== currentChatId) return;
      if (res && res.context_stats) {
        echoContextGauge.set(res.context_stats);
      } else {
        echoContextGauge.set({});
      }
    } catch (e) {
      if (seq === refreshSeq && cid === currentChatId) {
        echoContextGauge.set({});
      }
      // Silencieux si pas encore de session
    } finally {
      if (forceRefresh) {
        activeForceRefreshes = Math.max(0, activeForceRefreshes - 1);
        isRefreshing = activeForceRefreshes > 0;
      }
    }
  };

  $: normalizedChatId = chatId && chatId.trim() ? chatId.trim() : "_new";
  $: if (mounted && normalizedChatId !== currentChatId) {
    currentChatId = normalizedChatId;
    void refreshStats(normalizedChatId, false);
  }
  $: if (mounted && $echoLlmCatalogVersion !== lastCatalogVersion) {
    lastCatalogVersion = $echoLlmCatalogVersion;
    void refreshStats(normalizedChatId, false);
  }

  const handleClickOutside = (e: MouseEvent) => {
    if (
      showPopover &&
      containerRef &&
      !containerRef.contains(e.target as Node)
    ) {
      showPopover = false;
    }
  };

  const updatePopoverPosition = () => {
    if (showPopover && containerRef) {
      popoverStyle = computeClampedPopoverStyle(containerRef, 368);
    }
  };

  const handleClick = () => {
    if (clickTimer) {
      clearTimeout(clickTimer);
      clickTimer = null;
    }
    clickTimer = setTimeout(() => {
      clickTimer = null;
      showPopover = !showPopover;
      if (showPopover) {
        popoverStyle = computeClampedPopoverStyle(containerRef, 368);
      }
    }, 200);
  };

  const handleDoubleClick = () => {
    if (clickTimer) {
      clearTimeout(clickTimer);
      clickTimer = null;
    }
    void refreshStats(normalizedChatId, true);
  };

  onMount(() => {
    mounted = true;
    window.addEventListener("click", handleClickOutside);
    window.addEventListener("resize", updatePopoverPosition);
    currentChatId = normalizedChatId;
    lastCatalogVersion = $echoLlmCatalogVersion;
    void refreshStats(normalizedChatId, false);
    void loadEchoPricingRates();
  });

  onDestroy(() => {
    if (clickTimer) {
      clearTimeout(clickTimer);
      clickTimer = null;
    }
    if (typeof window !== "undefined") {
      window.removeEventListener("click", handleClickOutside);
      window.removeEventListener("resize", updatePopoverPosition);
    }
  });

  $: stats = $echoContextGauge;
  $: activeModelKey = $echoActiveModel || "";
  $: activeBinding = activeModelKey
    ? ($echoEffectiveBindings?.[activeModelKey] ?? null)
    : null;
  $: clientMaxInputTokens =
    typeof activeBinding?.max_input_tokens === "number" &&
    activeBinding.max_input_tokens > 0
      ? activeBinding.max_input_tokens
      : 0;
  $: maxTokens = clientMaxInputTokens || stats?.max_tokens || DEFAULT_MAX_TOKENS;
  $: cachedTokens = stats?.cached_tokens ?? stats?.cachedContentTokenCount ?? 0;
  $: rawPromptTokens = stats?.prompt_tokens ?? stats?.promptTokenCount ?? 0;
  $: activePromptTokens = Math.max(0, rawPromptTokens - cachedTokens);
  $: genTokens = stats?.generation_tokens ?? stats?.candidatesTokenCount ?? 0;
  $: totalTokens =
    stats?.total_tokens ??
    stats?.totalTokenCount ??
    cachedTokens + activePromptTokens + genTokens;

  $: cachePct = Math.min(100, Math.max(0, (cachedTokens / maxTokens) * 100));
  $: promptPct = Math.min(
    100 - cachePct,
    Math.max(0, (activePromptTokens / maxTokens) * 100),
  );
  $: genPct = Math.min(
    100 - cachePct - promptPct,
    Math.max(0, (genTokens / maxTokens) * 100),
  );

  $: pct =
    stats?.percentage !== undefined &&
    (!clientMaxInputTokens ||
      !stats?.max_tokens ||
      clientMaxInputTokens === stats.max_tokens)
      ? Math.min(100, Math.max(0, stats.percentage))
      : Math.min(100, Math.max(0, (totalTokens / maxTokens) * 100));
  $: pctFormatted = pct.toFixed(1);

  $: compactions = stats?.compaction_count ?? 0;
  $: compactedTurns = stats?.compacted_turns ?? 0;
  $: isPending = stats?.is_pending ?? false;

  $: compactionStatus =
    normalizedChatId && normalizedChatId !== "_new"
      ? ($echoCompactionStatus[normalizedChatId] ?? null)
      : null;
  $: isCompacting = Boolean(compactionStatus?.active);
  $: compactionBadge = compactionStatus?.model
    ? getEchoModelBadge(compactionStatus.model)
    : null;
  $: compactingModelLabel = compactionBadge
    ? $i18n.t(compactionBadge.labelKey) || compactionBadge.label
    : (compactionStatus?.model ?? "");
  $: compactingLabel = !compactionStatus
    ? ""
    : compactionStatus.stage === "distilling" && compactingModelLabel
      ? $i18n.t("echo.gauge.compacting_distilling", {
          model: compactingModelLabel,
          count: compactionStatus.delta_turns ?? 0,
        })
      : compactionStatus.stage === "sealing"
        ? $i18n.t("echo.gauge.compacting_sealing")
        : $i18n.t("echo.gauge.compacting_preparing");

  $: deltaObj = stats?.delta ?? null;
  $: deltaTotal =
    deltaObj?.delta_total ?? stats?.delta_tokens ?? stats?.delta_capacity ?? 0;
  $: capacityLostPct =
    typeof deltaObj?.capacity_lost_pct === "number"
      ? deltaObj.capacity_lost_pct
      : 0;
  $: growthPct =
    typeof deltaObj?.growth_pct === "number" ? deltaObj.growth_pct : 0;

  // Identité & Quotas (polymorphe multi-moteurs)
  $: engineId = stats?.engine_id || "";
  $: engineLabel = stats?.engine_label || stats?.plan_name || "";
  $: userEmail = stats?.user_email || "";
  $: userTier = stats?.user_tier || "";
  $: authSources = Array.isArray(stats?.auth_sources) ? stats.auth_sources : [];
  $: projectId = stats?.project_id || "";
  $: tenantId = stats?.tenant_id || "";
  $: isOAuthActive = authSources.includes("OAUTH2");
  $: creditsVal = stats?.credits_val ?? "N/A";
  $: quotaType = stats?.quota_type || "UNKNOWN";
  $: quotaMode =
    stats?.quota_mode ||
    (quotaType === "USAGE_LEDGER"
      ? "usage_ledger"
      : quotaType === "UNMETERED"
        ? "unmetered"
        : isOAuthActive
          ? "windows_5h_weekly"
          : "unmetered");
  $: quotaPayload = stats?.quota_payload ?? null;
  $: ledgerTotals = quotaPayload?.totals ?? null;
  $: ledgerByModelEntries =
    quotaPayload?.by_model && typeof quotaPayload.by_model === "object"
      ? Object.entries(quotaPayload.by_model)
          .sort((a: [string, any], b: [string, any]) => {
            const costDiff =
              (b[1]?.estimated_cost_usd ?? 0) - (a[1]?.estimated_cost_usd ?? 0);
            if (costDiff !== 0) return costDiff;
            const tokA = (a[1]?.input_tokens ?? 0) + (a[1]?.output_tokens ?? 0);
            const tokB = (b[1]?.input_tokens ?? 0) + (b[1]?.output_tokens ?? 0);
            return tokB - tokA;
          })
          .slice(0, 4)
      : [];

  $: hasQuotaFrac = typeof stats?.quota_fraction === "number";
  $: quotaFrac =
    typeof stats?.quota_fraction === "number"
      ? Math.min(1, Math.max(0, stats.quota_fraction))
      : 0;
  $: quotaRingColor =
    quotaMode === "windows_5h_weekly"
      ? !hasQuotaFrac
        ? "#9ca3af"
        : quotaFrac < 0.2
          ? "#ef4444"
          : quotaFrac < 0.5
            ? "#f59e0b"
            : "#10b981"
      : quotaMode === "usage_ledger"
        ? "#0ea5e9"
        : "#10b981";
  $: ringDashOffset =
    quotaMode === "windows_5h_weekly"
      ? !hasQuotaFrac
        ? RING_CIRCUMFERENCE
        : RING_CIRCUMFERENCE * (1 - quotaFrac)
      : 0;

  $: quota5hPct =
    typeof stats?.quota_5h_fraction === "number"
      ? Math.round(stats.quota_5h_fraction * 100)
      : stats?.quotas?.five_hour_pct;
  $: quota5hReset = stats?.quota_5h_reset || "N/A";
  $: quota5hDisabled = Boolean(stats?.quota_5h_disabled);
  $: deltaQuota5h =
    typeof deltaObj?.delta_quota_5h === "number"
      ? deltaObj.delta_quota_5h
      : null;

  $: quotaWeeklyPct =
    typeof stats?.quota_weekly_fraction === "number"
      ? Math.round(stats.quota_weekly_fraction * 100)
      : stats?.quotas?.weekly_pct;
  $: quotaWeeklyReset = stats?.quota_weekly_reset || "N/A";
  $: deltaQuotaWeekly =
    typeof deltaObj?.delta_quota_weekly === "number"
      ? deltaObj.delta_quota_weekly
      : null;

  $: rpdRem = stats?.quota_rpd_rem ?? stats?.quotas?.rpd_usage;
  $: rpdLim = stats?.quota_rpd_lim ?? stats?.quotas?.rpd_limit;
  $: rpmRem = stats?.quota_rpm_rem;
  $: rpmLim = stats?.quota_rpm_lim;

  $: badgeBorder = isCompacting
    ? "border-violet-500/60 bg-violet-50/70 dark:bg-violet-950/30"
    : pct > 80
      ? "border-red-500/40 hover:border-red-500/70"
      : pct > 50
        ? "border-amber-500/40 hover:border-amber-500/70"
        : "border-gray-200/80 dark:border-gray-700/80 hover:border-emerald-500/50";

  const formatNumber = (num: number): string => {
    if (num >= 1_000_000) return (num / 1_000_000).toFixed(2) + "M";
    if (num >= 1_000) return (num / 1_000).toFixed(1) + "k";
    return num.toLocaleString($i18n.language || undefined);
  };

  const formatQuotaColor = (pctVal: number): string => {
    if (pctVal < 20) return "text-red-500";
    if (pctVal < 50) return "text-amber-500";
    return "text-emerald-500";
  };
</script>

<div
  class="echo-gauge-root relative flex flex-1 items-center min-w-[96px] max-w-full"
  bind:this={containerRef}
>
  <button
    type="button"
    class="w-full h-[1.875rem] flex items-center gap-1.5 px-2.5 text-xs font-mono font-medium rounded-xl border bg-gray-100/80 dark:bg-gray-800/80 hover:bg-gray-200/70 dark:hover:bg-gray-700/80 transition shadow-xs select-none {badgeBorder}"
    on:click={handleClick}
    on:dblclick|preventDefault|stopPropagation={handleDoubleClick}
    title={isCompacting ? compactingLabel : $i18n.t("echo.gauge.button_title")}
    aria-label={$i18n.t("echo.gauge.button_aria")}
  >
    {#if isCompacting}
      <svg
        class="w-3.5 h-3.5 shrink-0 animate-spin text-violet-600 dark:text-violet-400"
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        stroke-width="2.2"
        aria-hidden="true"
      >
        <path
          stroke-linecap="round"
          stroke-linejoin="round"
          d="M21 12a9 9 0 1 1-6.219-8.56"
        />
      </svg>
      <span
        class="flex-1 min-w-0 truncate text-left text-violet-700 dark:text-violet-300 font-medium"
      >
        {compactingLabel}
      </span>
    {:else}
      <!-- 1. Identité Google & Quota Ring (gauche) -->
      <div class="shrink-0 flex items-center">
        <svg
          width="18"
          height="18"
          viewBox="0 0 18 18"
          class="shrink-0 {isRefreshing
            ? 'animate-spin'
            : isPending
              ? 'animate-pulse'
              : ''}"
        >
          <circle
            cx="9"
            cy="9"
            r={RING_RADIUS}
            fill="none"
            stroke="currentColor"
            class="text-gray-300 dark:text-gray-600/60"
            stroke-width="2"
          />
          <circle
            cx="9"
            cy="9"
            r={RING_RADIUS}
            fill="none"
            stroke={quotaRingColor}
            stroke-width="2"
            stroke-dasharray={RING_CIRCUMFERENCE}
            stroke-dashoffset={ringDashOffset}
            transform="rotate(-90 9 9)"
            stroke-linecap="round"
          />
          <path
            d="M9 5.5a2 2 0 0 0-2 2V9h4V7.5a2 2 0 0 0-2-2Zm2.75 3.5h-5.5a.75.75 0 0 0-.75.75v3a.75.75 0 0 0 .75.75h5.5a.75.75 0 0 0 .75-.75v-3a.75.75 0 0 0-.75-.75Z"
            fill="currentColor"
            class="text-gray-700 dark:text-gray-200"
            opacity="0.85"
          />
        </svg>
      </div>

      <!-- 2. Barre de Contexte 3 segments redimensionnable (centre) -->
      <div
        class="flex flex-1 min-w-[28px] h-1.5 bg-gray-200 dark:bg-gray-700 rounded-full overflow-hidden"
      >
        {#if cachePct > 0}
          <div
            class="h-full bg-violet-500 transition-all duration-300"
            style="width: {cachePct}%"
          ></div>
        {/if}
        {#if promptPct > 0}
          <div
            class="h-full bg-emerald-500 transition-all duration-300"
            style="width: {promptPct}%"
          ></div>
        {/if}
        {#if genPct > 0}
          <div
            class="h-full bg-amber-500 transition-all duration-300"
            style="width: {genPct}%"
          ></div>
        {/if}
      </div>

      <!-- 3. Session & Différentiel (droite) -->
      <div class="shrink-0 flex items-center gap-1">
        <span class="text-gray-800 dark:text-gray-200 font-semibold"
          >{pctFormatted}%</span
        >
        <span class="echo-gauge-tokens text-gray-400 dark:text-gray-500">
          ({formatNumber(totalTokens)})
        </span>
        {#if capacityLostPct !== 0}
          <span
            class="echo-gauge-delta items-center px-1.5 py-0.5 rounded-full text-[10px] font-medium border {capacityLostPct >
            0
              ? 'bg-red-500/10 text-red-500 border-red-500/25'
              : 'bg-emerald-500/10 text-emerald-500 border-emerald-500/25'}"
          >
            {capacityLostPct > 0 ? "-" : "+"}{Math.abs(capacityLostPct).toFixed(
              2,
            )}%
          </span>
        {/if}
      </div>
    {/if}
  </button>

  <!-- Popover détaillé vers le haut -->
  {#if showPopover}
    <div
      style={popoverStyle}
      class="bottom-full mb-2 absolute max-h-[min(75dvh,28rem)] overflow-y-auto p-4 rounded-xl shadow-xl bg-white dark:bg-gray-900 border border-gray-200 dark:border-gray-800 text-xs z-50 animate-in fade-in zoom-in-95 duration-150"
    >
      <!-- En-tête -->
      <div
        class="flex items-center justify-between pb-2 mb-3 border-b border-gray-100 dark:border-gray-800"
      >
        <div class="flex flex-col">
          <span class="font-semibold text-gray-900 dark:text-white">
            {$i18n.t("echo.gauge.popover_title")}
          </span>
          <span class="text-[10px] text-gray-400 dark:text-gray-500">
            {engineLabel || $i18n.t("echo.gauge.popover_subtitle")}
          </span>
        </div>
        <button
          type="button"
          class="p-1.5 rounded-lg bg-gray-100 dark:bg-gray-800 hover:bg-gray-200 dark:hover:bg-gray-700 text-gray-600 dark:text-gray-300 transition"
          on:click|stopPropagation={() => refreshStats(normalizedChatId, true)}
          title={$i18n.t("echo.gauge.refresh_title")}
          aria-label={$i18n.t("echo.gauge.refresh_aria")}
          disabled={isRefreshing}
        >
          <svg
            class="w-3.5 h-3.5 {isRefreshing
              ? 'animate-spin text-emerald-500'
              : ''}"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="2"
            stroke-linecap="round"
            stroke-linejoin="round"
          >
            <path d="M21 12a9 9 0 1 1-9-9c2.52 0 4.93 1 6.74 2.74L21 8" />
            <path d="M21 3v5h-5" />
          </svg>
        </button>
      </div>

      <!-- Section 1 : Contexte & Session -->
      <div class="space-y-2 mb-3">
        <div
          class="flex justify-between font-mono text-gray-600 dark:text-gray-400"
        >
          <span>{$i18n.t("echo.gauge.total_tokens")}</span>
          <span class="font-bold text-gray-900 dark:text-white">
            {totalTokens.toLocaleString($i18n.language || undefined)} / {formatNumber(maxTokens)} ({pctFormatted}%)
          </span>
        </div>
        <div
          class="flex w-full h-2 bg-gray-200 dark:bg-gray-700 rounded-full overflow-hidden"
        >
          {#if cachePct > 0}
            <div class="h-full bg-violet-500" style="width: {cachePct}%"></div>
          {/if}
          {#if promptPct > 0}
            <div
              class="h-full bg-emerald-500"
              style="width: {promptPct}%"
            ></div>
          {/if}
          {#if genPct > 0}
            <div class="h-full bg-amber-500" style="width: {genPct}%"></div>
          {/if}
        </div>

        <div class="space-y-1 pt-1 font-mono text-[11px]">
          <div class="flex justify-between text-gray-600 dark:text-gray-400">
            <span class="flex items-center gap-1.5">
              <span class="w-2 h-2 rounded-full bg-violet-500"></span>
              {$i18n.t("echo.gauge.cache_label")}
            </span>
            <span class="text-violet-500 font-semibold"
              >{cachedTokens.toLocaleString($i18n.language || undefined)}</span
            >
          </div>
          <div class="flex justify-between text-gray-600 dark:text-gray-400">
            <span class="flex items-center gap-1.5">
              <span class="w-2 h-2 rounded-full bg-emerald-500"></span>
              {$i18n.t("echo.gauge.active_prompt_label")}
            </span>
            <span class="text-emerald-500 font-semibold"
              >{activePromptTokens.toLocaleString($i18n.language || undefined)}</span
            >
          </div>
          <div class="flex justify-between text-gray-600 dark:text-gray-400">
            <span class="flex items-center gap-1.5">
              <span class="w-2 h-2 rounded-full bg-amber-500"></span>
              {$i18n.t("echo.gauge.generation_label")}
            </span>
            <span class="text-amber-500 font-semibold"
              >{genTokens.toLocaleString($i18n.language || undefined)}</span
            >
          </div>
          {#if compactions > 0}
            <div class="flex justify-between text-cyan-500">
              <span>{$i18n.t("echo.gauge.compactions_label")}</span>
              <span class="font-semibold"
                >#{compactions} ({$i18n.t("echo.gauge.compacted_turns", { count: compactedTurns })})</span
              >
            </div>
          {/if}
          {#if deltaTotal !== 0 || capacityLostPct !== 0 || growthPct !== 0}
            <div
              class="flex justify-between text-gray-500 pt-1 border-t border-gray-100 dark:border-gray-800/70"
            >
              <span>{$i18n.t("echo.gauge.turn_delta_label")}</span>
              <span class="font-semibold text-gray-800 dark:text-gray-200">
                {deltaTotal > 0 ? "+" : ""}{deltaTotal.toLocaleString($i18n.language || undefined)} tok
                {#if capacityLostPct !== 0}
                  ({capacityLostPct > 0 ? "-" : "+"}{Math.abs(
                    capacityLostPct,
                  ).toFixed(2)}%)
                {/if}
                {#if growthPct !== 0}
                  · {growthPct > 0 ? "+" : ""}{growthPct}%
                {/if}
              </span>
            </div>
          {/if}
        </div>
      </div>

      <!-- Section 2 : Moteur & Identité -->
      <div
        class="py-2.5 border-t border-gray-100 dark:border-gray-800 space-y-1 font-mono text-[11px]"
      >
        <div
          class="font-sans font-semibold text-[11px] uppercase tracking-wide text-gray-500 dark:text-gray-400 mb-1"
        >
          {$i18n.t("echo.gauge.identity_section")}
        </div>
        <div
          class="flex justify-between gap-2 text-gray-600 dark:text-gray-400"
        >
          <span>{$i18n.t("echo.gauge.engine_label")}</span>
          <span class="font-semibold text-gray-900 dark:text-gray-100 truncate">
            {engineLabel || engineId || "N/A"}
          </span>
        </div>
        {#if authSources.length > 0}
          <div
            class="flex justify-between gap-2 text-gray-600 dark:text-gray-400"
          >
            <span>{$i18n.t("echo.gauge.source_label")}</span>
            <span class="font-semibold text-gray-900 dark:text-gray-100 truncate">
              {authSources.join(", ")}
            </span>
          </div>
        {/if}
        {#if isOAuthActive || userEmail}
          <div
            class="flex justify-between gap-2 text-gray-600 dark:text-gray-400"
          >
            <span>{$i18n.t("echo.gauge.account_label")}</span>
            <span
              class="font-semibold text-gray-900 dark:text-gray-100 truncate"
              title={userEmail}
            >
              {userEmail || "N/A"}
            </span>
          </div>
        {/if}
        {#if userTier}
          <div
            class="flex justify-between gap-2 text-gray-600 dark:text-gray-400"
          >
            <span>{$i18n.t("echo.gauge.tier_label")}</span>
            <span class="font-semibold text-sky-500">{userTier}</span>
          </div>
        {/if}
        {#if projectId && projectId !== tenantId}
          <div
            class="flex justify-between gap-2 text-gray-600 dark:text-gray-400"
          >
            <span>{$i18n.t("echo.gauge.personal_project_label")}</span>
            <span class="truncate text-gray-800 dark:text-gray-200"
              >{projectId}</span
            >
          </div>
        {/if}
        {#if isOAuthActive && tenantId}
          <div
            class="flex justify-between gap-2 text-gray-600 dark:text-gray-400"
          >
            <span>{$i18n.t("echo.gauge.tenant_label")}</span>
            <span class="text-emerald-500 font-semibold truncate">{tenantId}</span
            >
          </div>
        {/if}
      </div>

      <!-- Section 3 : Quotas / Consommation polymorphe -->
      {#if quotaMode === "windows_5h_weekly"}
        <div
          class="pt-2.5 border-t border-gray-100 dark:border-gray-800 space-y-1 font-mono text-[11px]"
        >
          <div
            class="font-sans font-semibold text-[11px] uppercase tracking-wide text-gray-500 dark:text-gray-400 mb-1"
          >
            {$i18n.t("echo.gauge.quotas_section")}
          </div>
          <div class="flex justify-between text-gray-600 dark:text-gray-400">
            <span>{$i18n.t("echo.gauge.ai_credits_label")}</span>
            <span class="font-semibold text-emerald-500">{creditsVal}</span>
          </div>
          {#if quota5hDisabled}
            <div class="flex justify-between text-gray-500">
              <span>{$i18n.t("echo.gauge.window_5h_label")}</span>
              <span>{$i18n.t("echo.gauge.disabled")}</span>
            </div>
          {:else if quota5hPct !== null && quota5hPct !== undefined}
            <div class="flex justify-between text-gray-600 dark:text-gray-400">
              <span>{$i18n.t("echo.gauge.window_5h_label")}</span>
              <span>
                <b class={formatQuotaColor(quota5hPct)}>{quota5hPct}%</b>
                {#if deltaQuota5h !== null}
                  <span
                    class="ml-1 text-[10px] {deltaQuota5h < 0
                      ? 'text-red-500'
                      : deltaQuota5h > 0
                        ? 'text-emerald-500'
                        : 'text-gray-400'}"
                  >
                    ({deltaQuota5h > 0 ? "+" : ""}{deltaQuota5h}%)
                  </span>
                {/if}
                {#if quota5hReset && quota5hReset !== "N/A"}
                  <span class="text-[10px] text-gray-400 ml-1"
                    >· {quota5hReset}</span
                  >
                {/if}
              </span>
            </div>
          {/if}
          {#if quotaWeeklyPct !== null && quotaWeeklyPct !== undefined}
            <div class="flex justify-between text-gray-600 dark:text-gray-400">
              <span>{$i18n.t("echo.gauge.weekly_label")}</span>
              <span>
                <b class={formatQuotaColor(quotaWeeklyPct)}>{quotaWeeklyPct}%</b>
                {#if deltaQuotaWeekly !== null}
                  <span
                    class="ml-1 text-[10px] {deltaQuotaWeekly < 0
                      ? 'text-red-500'
                      : deltaQuotaWeekly > 0
                        ? 'text-emerald-500'
                        : 'text-gray-400'}"
                  >
                    ({deltaQuotaWeekly > 0 ? "+" : ""}{deltaQuotaWeekly}%)
                  </span>
                {/if}
                {#if quotaWeeklyReset && quotaWeeklyReset !== "N/A"}
                  <span class="text-[10px] text-gray-400 ml-1"
                    >· {quotaWeeklyReset}</span
                  >
                {/if}
              </span>
            </div>
          {/if}
          {#if rpdRem !== null && rpdRem !== undefined && rpdRem !== "" && rpdRem !== "N/A"}
            <div class="flex justify-between text-gray-600 dark:text-gray-400">
              <span>RPD:</span>
              <span class="font-semibold">{rpdRem} / {rpdLim ?? "∞"}</span>
            </div>
          {/if}
          {#if rpmRem !== null && rpmRem !== undefined && rpmRem !== "" && rpmRem !== "N/A"}
            <div class="flex justify-between text-gray-600 dark:text-gray-400">
              <span>RPM:</span>
              <span class="font-semibold">{rpmRem} / {rpmLim ?? "∞"}</span>
            </div>
          {/if}
          <div class="flex justify-between text-gray-500">
            <span>{$i18n.t("echo.gauge.type_label")}</span>
            <span>{quotaType}</span>
          </div>
        </div>
      {:else if quotaMode === "usage_ledger"}
        <div
          class="pt-2.5 border-t border-gray-100 dark:border-gray-800 space-y-1 font-mono text-[11px]"
        >
          <div
            class="font-sans font-semibold text-[11px] uppercase tracking-wide text-gray-500 dark:text-gray-400 mb-1"
          >
            {$i18n.t("echo.gauge.ledger_section")}
          </div>
          <div class="flex justify-between text-gray-600 dark:text-gray-400">
            <span>{$i18n.t("echo.gauge.estimated_cost_label")}</span>
            <span class="font-semibold text-sky-500">
              {formatUsdAsCurrency(
                Number(ledgerTotals?.estimated_cost_usd ?? 0),
                $settings?.echoCurrency,
                $echoPricingRates,
                $i18n.language,
              )}
            </span>
          </div>
          <div class="flex justify-between text-gray-600 dark:text-gray-400">
            <span>{$i18n.t("echo.gauge.requests_count_label")}</span>
            <span class="font-semibold text-gray-900 dark:text-gray-100">
              {ledgerTotals?.requests_count ?? 0}
            </span>
          </div>
          {#if ledgerTotals}
            <div class="flex justify-between text-gray-600 dark:text-gray-400">
              <span>{$i18n.t("echo.gauge.ledger_tokens_label")}</span>
              <span class="font-semibold text-gray-800 dark:text-gray-200">
                {formatNumber(ledgerTotals.input_tokens ?? 0)} / {formatNumber(ledgerTotals.cached_tokens ?? 0)} / {formatNumber(ledgerTotals.output_tokens ?? 0)}
              </span>
            </div>
          {/if}
          {#if ledgerByModelEntries.length > 0}
            <div class="pt-1 border-t border-gray-100 dark:border-gray-800/70 space-y-0.5">
              {#each ledgerByModelEntries as [modelName, mStats]}
                <div class="flex justify-between text-[10px] text-gray-500 dark:text-gray-400">
                  <span class="truncate max-w-[11rem]">{modelName}</span>
                  <span class="font-semibold">
                    {formatUsdAsCurrency(
                      Number(mStats?.estimated_cost_usd ?? 0),
                      $settings?.echoCurrency,
                      $echoPricingRates,
                      $i18n.language,
                    )}
                  </span>
                </div>
              {/each}
            </div>
          {/if}
        </div>
      {:else}
        <div
          class="pt-2.5 border-t border-gray-100 dark:border-gray-800 space-y-1 font-mono text-[11px]"
        >
          <div
            class="font-sans font-semibold text-[11px] uppercase tracking-wide text-gray-500 dark:text-gray-400 mb-1"
          >
            {$i18n.t("echo.gauge.quotas_section")}
          </div>
          <div class="text-emerald-500 font-medium">
            {$i18n.t("echo.gauge.quota_unmetered")}
          </div>
        </div>
      {/if}
    </div>
  {/if}
</div>

<style>
  .echo-gauge-root {
    container-type: inline-size;
  }
  .echo-gauge-tokens,
  .echo-gauge-delta {
    display: none;
  }
  @container (min-width: 175px) {
    .echo-gauge-tokens {
      display: inline;
    }
  }
  @container (min-width: 220px) {
    .echo-gauge-delta {
      display: inline-flex;
    }
  }
</style>
