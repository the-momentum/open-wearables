<script lang="ts">
	import Pencil from '@lucide/svelte/icons/pencil';
	import { page } from '$app/state';
	import { resolve } from '$app/paths';
	import BackLink from '$lib/components/ui/BackLink.svelte';
	import Badge from '$lib/components/ui/Badge.svelte';
	import DeleteUserDialog from '$lib/components/users/DeleteUserDialog.svelte';
	import UserAvatar from '$lib/components/users/UserAvatar.svelte';
	import UserFormDialog from '$lib/components/users/UserFormDialog.svelte';
	import type { AppEntitlement } from '$lib/server/app-registration';
	import type { InvitationCode } from '$lib/server/invitations';
	import { fullName } from '$lib/users/avatar';
	import type { User } from '$lib/users/types';
	import InvitationDialog from './InvitationDialog.svelte';
	import UserHeaderActions from './UserHeaderActions.svelte';
	import UserIdentityMeta from './UserIdentityMeta.svelte';
	import { messageFrom } from '$lib/utils/forms.svelte';

	let { user }: { user: User } = $props();

	let editing = $state(false);
	let deleting = $state(false);
	let inviting = $state(false);

	const name = $derived(fullName(user) || 'Unnamed user');

	// A layout is not given `form`, so the action results are read off the page.
	type InviteResult = {
		action?: string;
		message?: string;
		invitation?: InvitationCode | null;
		appEnabled?: boolean;
		seats?: AppEntitlement | null;
		mobileApp?: boolean;
		sentTo?: string;
	};
	const form = $derived(page.form as InviteResult | null);
	const messageFor = (action: string) => messageFrom(form, action);

	// Kept rather than derived: emailing the invitation replaces page.form, and the
	// dialog must keep showing the code it is about.
	let invite = $state<InviteResult | null>(null);
	$effect(() => {
		// Without a code too: the dialog then says the app has to be registered first.
		if (form?.action === 'invite' && (form.invitation || form.mobileApp)) {
			invite = form;
			inviting = true;
		}
	});
</script>

<div class="flex flex-col gap-3">
	<BackLink href={resolve('/users')}>Users</BackLink>

	<!-- No flex-wrap: the identity block is min-w-0 and shrinks instead, so the
	     actions stay on the name's row rather than dropping to a line of their
	     own. On a phone only the menu is left there. -->
	<div class="flex items-start justify-between gap-3">
		<div class="flex min-w-0 items-start gap-3 sm:gap-4">
			<UserAvatar {user} size="lg" />
			<div class="min-w-0 flex-1">
				<div class="flex flex-wrap items-center gap-2">
					<h1 class="truncate text-xl font-medium text-foreground sm:text-2xl">{name}</h1>
					<!-- Before the badge, so a narrow screen wraps the badge onto its own
					     line rather than leaving the pencil stranded there. -->
					<button
						type="button"
						onclick={() => (editing = true)}
						aria-label="Edit user"
						title="Edit user"
						class="grid size-8 place-items-center rounded-lg text-muted-foreground transition-colors hover:bg-surface-muted hover:text-foreground"
					>
						<Pencil size={15} aria-hidden="true" />
					</button>
					{#if user.has_active_connection}
						<Badge tone="success">Connected</Badge>
					{:else}
						<Badge tone="neutral">No active connection</Badge>
					{/if}
				</div>
				<div class="mt-1">
					<UserIdentityMeta {user} />
				</div>
			</div>
		</div>

		<UserHeaderActions {user} ondelete={() => (deleting = true)} />
	</div>
</div>

<UserFormDialog bind:open={editing} {user} message={messageFor('update')} />

<DeleteUserDialog bind:open={deleting} {user} message={messageFor('delete')} />

<InvitationDialog
	bind:open={inviting}
	{user}
	invitation={invite?.invitation ?? null}
	appEnabled={invite?.appEnabled ?? false}
	seats={invite?.seats ?? null}
	mobileApp={invite?.mobileApp ?? false}
	sentTo={form?.action === 'emailInvite' ? form.sentTo : undefined}
	emailMessage={messageFor('emailInvite')}
/>
