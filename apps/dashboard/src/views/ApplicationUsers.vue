<script setup lang="ts">
import { computed, onBeforeUnmount, ref, shallowRef, watch } from 'vue';
import type { ApplicationAuthSettings, ApplicationUser } from '@kestrel/client';
import { api, currentProject, errorMessage, notify, state } from '../lib/store';
import Icon from '../components/Icon.vue';
import Modal from '../components/Modal.vue';
import ApplicationSignup from '../components/ApplicationSignup.vue';
const settings = shallowRef<ApplicationAuthSettings | null>(null);
const users = shallowRef<ApplicationUser[]>([]);
const selected = shallowRef<ApplicationUser | null>(null);
const changing = shallowRef<ApplicationUser | null>(null);
const enabled = ref(false); const datasets = ref<string[]>([]);
const loading = ref(false); const busy = ref(false); const error = ref('');
const signupOpen = ref(false);
const cursors = ref<(string | undefined)[]>([undefined]);
const next = ref<string | null>(null);
const allowed = computed(() => state.collections.filter((c) => settings.value?.enabled_collections.includes(c.name)));
const endpoint = computed(() => `/v1/app/${state.projectId}/auth/signup`);
let generation = 0;
let controller: AbortController | undefined;
async function load() {
  const version = ++generation; controller?.abort(); controller = new AbortController();
  users.value = []; error.value = '';
  if (!state.projectId) return;
  loading.value = true;
  try {
    const [config, page] = await Promise.all([
      api.value.getApplicationAuth(state.projectId, controller.signal),
      api.value.listApplicationUsers(state.projectId, { limit: 50, after: cursors.value[cursors.value.length - 1], signal: controller.signal }),
    ]);
    if (version === generation) { settings.value = config; users.value = page.users; next.value = page.next_cursor; enabled.value = config.enabled; datasets.value = [...config.enabled_collections]; }
  } catch (e) { if (version === generation) error.value = errorMessage(e); }
  finally { if (version === generation) loading.value = false; }
}
watch(() => state.projectId, () => { signupOpen.value = false; settings.value = null; selected.value = null; changing.value = null; cursors.value = [undefined]; void load(); }, { immediate: true });
onBeforeUnmount(() => { generation++; controller?.abort(); });
async function save() {
  busy.value = true; error.value = '';
  const projectId = state.projectId;
  try {
    const config = await api.value.setApplicationAuth(projectId, { enabled: enabled.value, enabled_collections: datasets.value });
    if (projectId === state.projectId) { settings.value = config; notify('Application auth and dataset permissions saved.'); }
  } catch (e) { if (projectId === state.projectId) error.value = errorMessage(e); }
  finally { busy.value = false; }
}
async function changeState() {
  if (!changing.value) return;
  busy.value = true; error.value = '';
  const projectId = state.projectId;
  try {
    await api.value.setApplicationUserDisabled(projectId, changing.value.id, !changing.value.disabled_at);
    if (projectId === state.projectId) { changing.value = null; await load(); notify('Account status saved; previous sessions and pending OTPs revoked.'); }
  } catch (e) { if (projectId === state.projectId) error.value = errorMessage(e); }
  finally { busy.value = false; }
}
function nextPage() { if (next.value) { cursors.value.push(next.value); void load(); } }
function previousPage() { if (cursors.value.length > 1) { cursors.value.pop(); void load(); } }
</script>
<template>
  <div class="page-heading"><div><div class="eyebrow">IDENTITY + DATA, CONNECTED</div><h1>Application users<span class="heading-dot">.</span></h1><p>Customer signup, email verification, profiles, and owned datasets in one project.</p></div><button class="button secondary" :disabled="loading || !state.projectId" @click="load"><Icon name="database" :size="15" />Refresh</button></div>
  <p v-if="error" class="error-box" role="alert">{{ error }}</p>
  <div v-if="!currentProject" class="panel empty-state"><h2>Select a project</h2><p>Application identities are isolated per project.</p></div>
  <p v-else-if="loading" role="status" class="identity-loading">Loading application identity…</p>
  <template v-else-if="settings">
    <p v-if="state.demo" class="identity-note">Demo settings are ephemeral. Real signups, OTP delivery, and customer accounts require a connected control plane; this demo does not create pretend verified users.</p>
    <div class="identity-stats">
      <div class="panel"><span>Total customers</span><strong>{{ settings.total_users.toLocaleString() }}</strong><small>{{ settings.total_users - settings.verified_users }} pending verification</small></div>
      <div class="panel"><span>Email verified</span><strong>{{ settings.verified_users.toLocaleString() }}</strong><small>{{ settings.disabled_users }} disabled accounts</small></div>
      <div class="panel"><span>User-owned records</span><strong>{{ settings.owned_records.toLocaleString() }}</strong><small>Stored alongside collection datasets</small></div>
    </div>
    <section class="panel identity-settings">
      <div class="identity-section-heading"><div><h2>Signup & dataset access</h2><p class="muted">Only workspace owners and admins can manage application identities.</p></div><span class="pill" :class="{ neutral: !settings.enabled }">{{ settings.enabled ? 'Enabled' : 'Disabled by default' }}</span></div>
      <form @submit.prevent="save">
        <label class="identity-checkbox"><input v-model="enabled" type="checkbox" />Allow project application authentication</label>
        <p class="identity-note">Public signup requires email verification before issuing a session. Login requires a password and a fresh email code. Disabling this feature blocks application sessions without deleting accounts or datasets.</p>
        <fieldset><legend>Collections available to application users</legend><p class="identity-note">Each user can only read and change their own records. Existing administrator records are never automatically assigned to customers.</p><label v-for="collection in state.collections" :key="collection.id" class="identity-checkbox"><input v-model="datasets" type="checkbox" :value="collection.name" :aria-label="`Allow customer-owned records in ${collection.name}`" />{{ collection.name }}<span class="muted">Owner-only access</span></label><p v-if="!state.collections.length" class="identity-note">Create a collection first, then opt it in here.</p></fieldset>
        <div class="identity-delivery"><Icon name="shield" :size="19" /><div><strong>OTP delivery: {{ settings.delivery.replaceAll('_', ' ') }}</strong><p v-if="settings.delivery === 'unconfigured'">Configure SMTP_HOST and SMTP_FROM on the API before testing signup. The API fails closed when email delivery is unavailable.</p><p v-else-if="settings.delivery === 'development_file'">Local test mailbox only: .kestrel/otp-outbox.ndjson. Never expose this file publicly.</p><p v-else>Codes are delivered by your SMTP service with TLS. Codes and password hashes are never displayed in this dashboard.</p></div></div>
        <div class="identity-actions"><button class="button primary" :disabled="busy">{{ busy ? 'Saving…' : 'Save auth settings' }}</button><button type="button" class="button secondary" :disabled="state.demo || !settings.enabled || settings.delivery === 'unconfigured' || !currentProject.api_enabled" @click="signupOpen = true">Test signup & user data</button></div>
      </form>
    </section>
    <section class="panel identity-users">
      <div class="identity-section-heading"><div><h2>Customer directory</h2><p class="muted">Application users are not workspace members. Profiles never include credential or OTP digests.</p></div><span class="count-badge">{{ settings.total_users }} total</span></div>
      <div v-if="!users.length" class="empty-state"><Icon name="shield" :size="30" /><h2>No customer accounts on this page</h2><p>Enable authentication and use the signup API. Accounts appear as pending until their email code is verified.</p></div>
      <div v-else class="table-scroll"><table class="data-table"><thead><tr><th>Customer</th><th>Status</th><th>Created</th><th>Actions</th></tr></thead><tbody><tr v-for="user in users" :key="user.id"><td><strong>{{ user.email }}</strong><br><code>{{ user.id }}</code></td><td><span class="pill" :class="{ neutral: !user.email_verified_at || !!user.disabled_at }">{{ user.disabled_at ? 'Disabled' : user.email_verified_at ? 'Verified' : 'Pending OTP' }}</span></td><td>{{ user.created_at.slice(0, 10) }}</td><td><button class="text-button" @click="selected = user">Profile</button><button class="text-button" :disabled="busy" @click="changing = user">{{ user.disabled_at ? 'Enable' : 'Disable' }}</button></td></tr></tbody></table></div>
      <footer class="table-footer"><span>Page {{ cursors.length }} · {{ users.length }} loaded customers</span><div><button class="button secondary small-button" :disabled="cursors.length === 1 || loading" @click="previousPage">Previous</button><button class="button secondary small-button" :disabled="!next || loading" @click="nextPage">Next</button></div></footer>
    </section>
    <section class="panel identity-settings">
      <h2>One project, clear boundaries</h2><div class="identity-flow"><span>Signup email</span><Icon name="arrow" :size="16" /><span>Verify 6-digit OTP</span><Icon name="arrow" :size="16" /><span>Application session</span><Icon name="arrow" :size="16" /><span>Owner-scoped datasets</span></div><pre><code>POST {{ endpoint }}
{ "email": "customer@example.com" }</code></pre><p class="identity-note">OTP lifetime: {{ settings.otp_ttl_seconds / 60 }} minutes · {{ settings.otp_max_attempts }} guesses · {{ settings.resend_cooldown_seconds }}s resend cooldown · 5 emails/account/hour. Use a separate SDK client for application sessions. Workspace registration is unchanged.</p><RouterLink class="text-link" to="/records">Browse all project datasets <Icon name="arrow" :size="14" /></RouterLink>
    </section>
  </template>
  <Modal v-if="selected" title="Customer profile" @close="selected = null"><p>{{ selected.email }}</p><p class="identity-note">Application user ID: <code>{{ selected.id }}</code></p><pre>{{ JSON.stringify(selected.profile, null, 2) }}</pre><p class="identity-note">Verified: {{ selected.email_verified_at ?? 'Not yet verified' }}</p><p class="identity-note">Find records with this owner ID in Data explorer. Administrators can inspect all project records; customer sessions can access only their own.</p></Modal>
  <Modal v-if="changing" :title="changing.disabled_at ? 'Enable customer?' : 'Disable customer?'" @close="changing = null"><p>{{ changing.email }}</p><p class="identity-note">This revokes existing customer sessions and pending OTPs. Records are retained. Enabling does not restore previous sessions.</p><div class="modal-actions"><button class="button secondary" :disabled="busy" @click="changing = null">Cancel</button><button class="button primary" :disabled="busy" @click="changeState">Confirm account change</button></div></Modal>
  <ApplicationSignup v-if="signupOpen && settings" :key="state.projectId" :project-id="state.projectId" :delivery="settings.delivery" :collections="allowed" @close="signupOpen = false" @changed="load" />
</template>
<style scoped>
.identity-loading{padding:30px;color:var(--muted)}.identity-stats{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:18px;margin:20px 0}.identity-stats>div{display:flex;flex-direction:column;padding:22px;gap:10px}.identity-stats span{font-size:12px;color:var(--muted)}.identity-stats strong{font-size:30px}.identity-stats small{font-size:11px;color:var(--muted)}.identity-settings,.identity-users{margin-bottom:22px}.identity-settings{padding:24px}.identity-section-heading{display:flex;align-items:center;justify-content:space-between;gap:15px;margin-bottom:20px}.identity-section-heading p{font-size:11px;margin-top:7px}.identity-checkbox{display:flex;align-items:center;gap:10px;font-size:12px;margin:15px 0}.identity-checkbox input{width:16px;height:16px;accent-color:var(--green)}.identity-note{font-size:12px;line-height:1.8;color:var(--muted);margin:12px 0}.identity-settings fieldset{border:1px solid var(--border);border-radius:8px;padding:8px 18px;margin:20px 0}.identity-settings legend{font-size:12px;padding:0 7px}.identity-delivery{display:flex;align-items:start;gap:12px;background:#f3f7ed;padding:15px;border-radius:8px;font-size:12px;margin:18px 0}.identity-delivery p{font-size:11px;margin-top:7px;color:var(--muted);overflow-wrap:anywhere}.identity-actions{display:flex;gap:10px;flex-wrap:wrap}.identity-users>.identity-section-heading{padding:22px 24px 0}.identity-flow{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin:20px 0;font-size:11px}.identity-flow span{background:#edf5e7;padding:8px;border-radius:5px}.identity-settings pre{white-space:pre-wrap;overflow-wrap:anywhere}@media(max-width:680px){.identity-stats{grid-template-columns:1fr;gap:10px}.identity-stats>div{padding:18px}.identity-settings{padding:18px}.identity-section-heading{flex-wrap:wrap}.identity-checkbox{flex-wrap:wrap}}
</style>
