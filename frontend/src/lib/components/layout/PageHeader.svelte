<script lang="ts">
	import type { Snippet } from 'svelte';
	import { MICRO } from '#lib/components/ui/typography.ts';
	import { cn } from '#lib/utils/cn.ts';

	let {
		title,
		description,
		truncate = false,
		above,
		actions
	}: {
		title: string;
		description: string;
		/** For a description that is data, a URL say, rather than a sentence. */
		truncate?: boolean;
		above?: Snippet;
		actions?: Snippet;
	} = $props();
</script>

<div class="flex flex-wrap items-start justify-between gap-3">
	<!-- Under a back link the design spaces the block out: 16 above the title, 8 below it. -->
	<div class={cn('flex min-w-0 flex-col', above ? 'gap-2' : 'gap-0.5')}>
		{#if above}<div class="mb-2">{@render above()}</div>{/if}
		<h1 class="text-base font-medium text-foreground lg:text-lg">{title}</h1>
		<p class={cn(MICRO, truncate && 'truncate')}>{description}</p>
	</div>
	{@render actions?.()}
</div>
