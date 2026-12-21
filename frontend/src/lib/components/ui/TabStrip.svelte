<script lang="ts">
	import type { Component } from 'svelte';
	import { navigating } from '$app/state';
	import BetaTag from './BetaTag.svelte';
	import ScrollFade from './ScrollFade.svelte';
	import { cn } from '#lib/utils/cn.ts';
	import { ICON } from './icon';

	export type Tab = {
		href: string;
		label: string;
		icon?: Component;
		/** Marks a section whose API is still moving under it. */
		beta?: boolean;
	};

	let {
		label,
		tabs,
		active,
		spaced = false
	}: {
		/** Names the strip for assistive tech. */
		label: string;
		tabs: Tab[];
		/** The href of the tab the reader is on. */
		active: string;
		/** Puts a small gap between the tabs, as the settings strip has. */
		spaced?: boolean;
	} = $props();

	let scroller = $state<HTMLDivElement>();

	// The clicked tab lights up at once, not when its data has loaded.
	const shown = $derived(
		tabs.find((tab) => tab.href === navigating.to?.url.pathname)?.href ?? active
	);

	// A strip parked at the left would hide the tab you just opened.
	$effect(() => {
		void shown;
		scroller
			?.querySelector('[aria-current="page"]')
			?.scrollIntoView({ block: 'nearest', inline: 'center' });
	});
</script>

<!-- Hrefs come from the caller, which resolves them. -->
<!-- eslint-disable svelte/no-navigation-without-resolve -->
<div class="-mx-4 sm:mx-0">
	<ScrollFade bind:scroller class="snap-x border-b border-border px-4 sm:px-0">
		<nav aria-label={label}>
			<ul class={cn('flex', spaced && 'gap-1')}>
				{#each tabs as tab (tab.href)}
					{@const current = tab.href === shown}
					<li>
						<a
							href={tab.href}
							aria-current={current ? 'page' : undefined}
							class={cn(
								'inline-flex snap-center items-center gap-2 border-b-2 px-3 py-2.5 text-sm whitespace-nowrap transition-colors',
								current
									? 'border-primary font-medium text-primary'
									: 'border-transparent text-muted-foreground hover:text-foreground'
							)}
						>
							{#if tab.icon}
								<tab.icon size={ICON.sm} aria-hidden="true" class="shrink-0" />
							{/if}
							{tab.label}
							{#if tab.beta}<BetaTag />{/if}
						</a>
					</li>
				{/each}
			</ul>
		</nav>
	</ScrollFade>
</div>
