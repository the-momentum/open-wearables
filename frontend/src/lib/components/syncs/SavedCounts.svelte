<script lang="ts">
	import Plus from '@lucide/svelte/icons/plus';
	import RefreshCw from '@lucide/svelte/icons/refresh-cw';
	import { ICON } from '#lib/components/ui/icon.ts';

	let {
		inserted,
		updated,
		plain = false
	}: {
		inserted: number;
		updated: number;
		/** Trailing a run's message: both counts as words, zeros included, no glyphs. */
		plain?: boolean;
	} = $props();
</script>

{#if plain}
	<span class="inline-flex flex-wrap items-center gap-x-1.5 text-xs text-muted-foreground">
		<span class="tabular-nums" title="Records created">{inserted} new</span>
		<span class="tabular-nums" title="Records already held, refreshed">{updated} updated</span>
	</span>
{:else}
	<span class="inline-flex flex-wrap items-center gap-x-3 text-xs text-muted-foreground">
		{#if inserted === 0 && updated === 0}
			Nothing saved
		{/if}
		{#if inserted > 0}
			<span class="flex items-center gap-1" title="Records created">
				<Plus size={ICON.xs} aria-hidden="true" class="text-muted-foreground/60" />
				<span class="text-secondary-foreground tabular-nums">{inserted}</span>
				new
			</span>
		{/if}
		{#if updated > 0}
			<span class="flex items-center gap-1" title="Records already held, refreshed">
				<RefreshCw size={ICON.xs} aria-hidden="true" class="text-muted-foreground/60" />
				<span class="text-secondary-foreground tabular-nums">{updated}</span>
				updated
			</span>
		{/if}
	</span>
{/if}
