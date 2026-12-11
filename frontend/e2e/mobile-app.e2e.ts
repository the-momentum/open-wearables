import { expect, test } from '@playwright/test';
import { signIn } from './support';

test.beforeEach(async ({ page, request }) => {
	await request.post('http://localhost:8787/__reset');
	await signIn(page);
});

test('leaves the Mobile app tab out until the instance switches it on', async ({ page }) => {
	const tabs = page.getByRole('navigation', { name: 'Settings sections' });
	await page.goto('/settings');
	await expect(tabs.getByRole('link', { name: 'Providers' })).toBeVisible();
	await expect(tabs.getByRole('link', { name: 'Mobile app' })).toHaveCount(0);
	await expect(tabs.getByRole('link', { name: 'Organisation' })).toHaveCount(0);

	const response = await page.goto('/settings/mobile-app');
	expect(response?.status()).toBe(404);
});

test('keeps registration, organisation and legal documents on one tab', async ({
	page,
	request
}) => {
	await request.post('http://localhost:8787/__mobile-app-on');
	const tabs = page.getByRole('navigation', { name: 'Settings sections' });
	await page.goto('/settings');
	await tabs.getByRole('link', { name: 'Mobile app' }).click();

	await expect(page).toHaveURL('/settings/mobile-app');
	await expect(tabs.getByRole('link', { name: 'Organisation' })).toHaveCount(0);
	await expect(page.getByRole('button', { name: 'Register instance' })).toBeVisible();
	await expect(
		page.getByRole('checkbox', {
			name: 'I agree to the Open Wearables Terms of Service on behalf of myself or my organization.'
		})
	).toBeVisible();
	await expect(page.getByRole('link', { name: 'Open Wearables Terms of Service' })).toHaveAttribute(
		'href',
		'https://openwearables.io/terms'
	);
	await expect(page.getByRole('link', { name: 'Privacy Policy', exact: true })).toHaveAttribute(
		'href',
		'https://openwearables.io/instance-privacy-policy'
	);
	await expect(page.getByLabel('Organisation name')).toHaveValue('Acme Health');
	await expect(page.getByLabel('Privacy policy URL')).toBeVisible();

	await page.getByLabel('Organisation name').fill('Acme Wellness');
	await page.getByRole('button', { name: 'Save' }).first().click();
	await expect(page.getByRole('status').filter({ hasText: 'Saved' })).toBeVisible();
	await page.reload();
	await expect(page.getByLabel('Organisation name')).toHaveValue('Acme Wellness');

	expect((await page.goto('/settings/organisation'))?.status()).toBe(404);
});
