<script lang="ts">
	import type { Snippet } from 'svelte';
	import { MICRO } from '#lib/components/ui/typography.ts';
	import { cn } from '#lib/utils/cn.ts';

	let {
		lead,
		title,
		meta,
		actions,
		below = false
	}: {
		/** A glyph or a logo, where the row has one. */
		lead?: Snippet;
		/** The name, and any badge that belongs beside it. */
		title: Snippet;
		/** The small print under the name. */
		meta?: Snippet;
		actions: Snippet;
		/** A phone lays the actions on a line of their own, under the small print. */
		below?: boolean;
	} = $props();

	// Without a lead or a line of their own, the actions sit beside both lines at every width.
	const beside = $derived(!lead && !below);
</script>

<!-- A grid, so a long name truncates rather than pushing the actions off. A lead makes
     the first line as tall as its tile, so the small print sits further below it. -->
<div
	class={cn(
		'grid items-center gap-x-3 py-3',
		lead ? 'gap-y-2 sm:gap-y-0.5' : 'gap-y-1',
		lead ? 'grid-cols-[auto_minmax(0,1fr)_auto]' : 'grid-cols-[minmax(0,1fr)_auto]'
	)}
>
	{#if lead}
		<div class={cn(meta && 'sm:row-span-2')}>{@render lead()}</div>
	{/if}

	<div class={cn('flex min-w-0 flex-wrap items-center gap-2', below && 'max-sm:col-span-2')}>
		{@render title()}
	</div>

	<div
		class={cn(
			'flex items-center justify-end gap-1.5',
			meta && (beside ? 'row-span-2' : 'sm:row-span-2'),
			below && 'max-sm:col-span-full max-sm:row-start-3 max-sm:mt-2 max-sm:justify-start'
		)}
	>
		{@render actions()}
	</div>

	{#if meta}
		<div
			class={cn(
				'flex flex-wrap items-center gap-y-1',
				!beside && 'col-span-2 sm:col-span-1',
				lead ? 'gap-x-2.5' : 'gap-x-2',
				lead && 'col-start-2',
				MICRO
			)}
		>
			{@render meta()}
		</div>
	{/if}
</div>
