<script lang="ts">
	import RefreshCw from '@lucide/svelte/icons/refresh-cw';
	import RefreshCcwDot from '@lucide/svelte/icons/refresh-ccw-dot';
	import { enhance } from '$app/forms';
	import { page } from '$app/state';
	import { resolve } from '$app/paths';
	import PageHeader from '#lib/components/layout/PageHeader.svelte';
	import SyncFilters from '#lib/components/syncs/SyncFilters.svelte';
	import SyncOverview from '#lib/components/syncs/SyncOverview.svelte';
	import SyncRunItem from '#lib/components/syncs/SyncRunItem.svelte';
	import Button from '#lib/components/ui/Button.svelte';
	import Card from '#lib/components/ui/Card.svelte';
	import EmptyState from '#lib/components/ui/EmptyState.svelte';
	import { ICON } from '#lib/components/ui/icon.ts';
	import Pagination from '#lib/components/ui/Pagination.svelte';
	import { LIST_FRAME } from '#lib/components/ui/table.ts';
	import { INLINE_LINK, MICRO } from '#lib/components/ui/typography.ts';
	import { providerLabel } from '#lib/providers/labels.ts';
	import { offsetHrefs } from '#lib/lists/offset.ts';
	import { filtered, SYNC_INDEX_LIMIT, SYNC_WINDOW } from '#lib/syncs/runs.ts';
	import { formatRelativeTime } from '#lib/utils/datetime.ts';
	import { createSubmitFlag } from '#lib/utils/forms.svelte.ts';
	import { formatNumber } from '#lib/utils/format.ts';
	import { plural } from '#lib/utils/text.ts';
	import type { PageData } from './$types';

	let { data }: { data: PageData } = $props();

	const { hrefFor, pageHref, sizeHref, stepHrefs } = $derived(offsetHrefs(page.url));

	const label = (provider: string) => providerLabel(data.providers, provider);
	const pages = $derived(Math.max(Math.ceil(data.total / data.size), 1));
	const isFiltered = $derived(filtered(data.filters));
	const refresh = createSubmitFlag();
</script>

<PageHeader
	title="Syncs"
	description="Every user's syncs from the last 24 hours, up to the newest {formatNumber(
		SYNC_INDEX_LIMIT
	)}, as Redis holds them."
>
	{#snippet actions()}
		<form
			method="POST"
			action="?/refresh"
			use:enhance={refresh.enhance}
			class="flex w-full flex-col gap-3 sm:w-auto sm:flex-row sm:items-center"
		>
			{#each Object.entries(data.filters) as [name, value] (name)}
				<input type="hidden" {name} {value} />
			{/each}
			<span class={MICRO}>Updated {formatRelativeTime(data.fetchedAt).toLowerCase()}</span>
			<Button type="submit" variant="outline" size="sm" disabled={refresh.submitting}>
				<RefreshCw
					size={ICON.xs}
					aria-hidden="true"
					class={refresh.submitting ? 'animate-spin' : ''}
				/>
				Refresh
			</Button>
		</form>
	{/snippet}
</PageHeader>

<SyncOverview counts={data.overview}>
	{plural(data.total, 'sync')} from {plural(data.overview.users, 'user')}{#if data.capped}
		- the newest {formatNumber(SYNC_WINDOW)}; more ran than one window holds, so narrow the filters
		to see the rest.{/if}
</SyncOverview>

<SyncFilters filters={data.filters} providers={data.providers} {hrefFor} />

{#if data.runs.length === 0}
	<Card>
		<EmptyState
			icon={RefreshCcwDot}
			title={isFiltered ? 'No syncs match these filters' : 'No syncs in the last 24 hours'}
			description={isFiltered
				? 'Clear a filter, or widen the one on the user.'
				: 'Nothing has synced in the last day. Runs older than that have left the buffer.'}
		/>
	</Card>
{:else}
	<ul class="overflow-hidden {LIST_FRAME}">
		{#each data.runs as run (run.run_id)}
			<SyncRunItem {run} label={label(run.provider)} />
		{/each}
	</ul>

	<Pagination
		page={data.page}
		size={data.size}
		total={data.total}
		{...stepHrefs(data.page, pages)}
		hrefFor={pageHref}
		sizeHrefFor={sizeHref}
		noun="syncs"
	/>
{/if}

<p class={MICRO}>
	Backfills are also stored in Postgres with no time limit, but only per user: open a run above for
	its stored record, or a user in

	<a href={resolve('users')} class={INLINE_LINK}>Users</a>
	for their whole history.
</p>
