<script lang="ts">
	import MonitorSmartphone from '@lucide/svelte/icons/monitor-smartphone';
	import { resolve } from '$app/paths';
	import SourceGroupCard from '#lib/components/sources/SourceGroupCard.svelte';
	import Caption from '#lib/components/ui/Caption.svelte';
	import Card from '#lib/components/ui/Card.svelte';
	import EmptyState from '#lib/components/ui/EmptyState.svelte';
	import { FOOTNOTE, INLINE_LINK } from '#lib/components/ui/typography.ts';
	import { brandOf } from '#lib/providers/labels.ts';
	import type { PageData } from './$types';

	let { data }: { data: PageData } = $props();
</script>

{#if data.groups.length === 0}
	<Card section>
		<EmptyState
			icon={MonitorSmartphone}
			title="No sources yet"
			description="A device or app shows up here with the first data it sends."
		/>
	</Card>
{:else}
	<div class="flex flex-col gap-4">
		<div class="flex flex-col gap-2">
			<Caption>In priority order</Caption>
			<div class="flex flex-col gap-3">
				{#each data.groups as group (group.provider)}
					<SourceGroupCard {group} brand={brandOf(data.providers, group.provider)} />
				{/each}
			</div>
		</div>
		<p class={FOOTNOTE}>
			Where sources cover the same day, summaries use the one higher in this order.

			<a href={resolve('settings/priorities')} class={INLINE_LINK}>Change the order</a>
		</p>
	</div>
{/if}
