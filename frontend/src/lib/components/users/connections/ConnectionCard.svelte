<script lang="ts">
	import ChevronDown from '@lucide/svelte/icons/chevron-down';
	import { ICON } from '#lib/components/ui/icon.ts';
	import type { Connection } from '#lib/connections/types.ts';
	import type { SyncRun } from '#lib/syncs/types.ts';
	import BackfillList from './BackfillList.svelte';
	import ConnectionHeader from './ConnectionHeader.svelte';
	import ConnectionRoutes from './ConnectionRoutes.svelte';
	import { noun } from '#lib/utils/text.ts';

	let {
		connection,
		label,
		viaSdk = false,
		backfills,
		onrevoke,
		onpurge
	}: {
		connection: Connection;
		label: string;
		/** Fed by the mobile SDK, so the app does the syncing. */
		viaSdk?: boolean;
		backfills: SyncRun[];
		onrevoke: () => void;
		onpurge: () => void;
	} = $props();

	const shared = $derived(connection.linked_user_ids.length);
</script>

<article class="flex flex-col gap-3 rounded-xl border border-border bg-card p-4">
	<ConnectionHeader {connection} {label} {onrevoke} {onpurge} />

	<ConnectionRoutes {connection} {viaSdk} />

	{#if shared > 0}
		<p class="text-xs text-muted-foreground">
			Shares this provider account with {shared} other {noun(shared, 'profile')}.
		</p>
	{/if}

	<!-- Native details: no state to hold, and it stays open across a form action
	     because the element is never replaced. -->
	<details class="group mt-auto border-t border-border pt-3">
		<summary
			class="flex cursor-pointer list-none items-center justify-between text-xs text-muted-foreground transition-colors hover:text-foreground"
		>
			<span>
				Historical backfill log
				<span class="tabular-nums">({backfills.length})</span>
			</span>
			<ChevronDown
				size={ICON.sm}
				aria-hidden="true"
				class="transition-transform group-open:rotate-180"
			/>
		</summary>

		<div class="mt-2.5">
			{#if backfills.length === 0}
				<p class="text-xs text-muted-foreground">
					No stored backfill for this provider. Live syncs are not kept here - see recent activity
					below.
				</p>
			{:else}
				<BackfillList runs={backfills} />
			{/if}
		</div>
	</details>
</article>
