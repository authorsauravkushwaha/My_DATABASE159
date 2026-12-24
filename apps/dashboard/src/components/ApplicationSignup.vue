<script setup lang="ts">
import { computed, onBeforeUnmount, ref, shallowRef } from 'vue';
import { KestrelClient, type ApplicationUser, type OtpReceipt } from '@kestrel/client';
import { errorMessage } from '../lib/store';
import { parseObject, sampleData } from '../lib/schema';
import type { Collection } from '@kestrel/client';
import Modal from './Modal.vue';
const props = defineProps<{ projectId: string; delivery: string; collections: Collection[] }>();
const emit = defineEmits<{ close: []; changed: [] }>();
// This instance must never replace the administrator's workspace client/token.
const application = new KestrelClient();
const email = ref(''); const password = ref(''); const code = ref('');
const receipt = shallowRef<OtpReceipt | null>(null);
const user = shallowRef<ApplicationUser | null>(null);
const busy = ref(false); const error = ref(''); const message = ref('');
const dataset = ref(props.collections[0]?.name ?? '');
const collection = computed(() => props.collections.find((c) => c.name === dataset.value));
const payload = ref(JSON.stringify(collection.value ? sampleData(collection.value.schema) : {}, null, 2));
let disposed = false;
onBeforeUnmount(() => { disposed = true; application.clearToken(); password.value = ''; code.value = ''; });
async function send() {
  busy.value = true; error.value = '';
  try {
    const next = await application.applicationSignup(props.projectId, email.value);
    if (!disposed) { receipt.value = next; message.value = next.message; emit('changed'); }
  } catch (e) { if (!disposed) error.value = errorMessage(e); }
  finally { if (!disposed) busy.value = false; }
}
async function verify() {
  if (!receipt.value) return;
  busy.value = true; error.value = '';
  try {
    const session = await application.verifyApplicationOtp(props.projectId, { challenge_id: receipt.value.challenge_id, code: code.value, password: password.value });
    if (disposed) return;
    application.setToken(session.access_token); user.value = session.user;
    password.value = ''; code.value = ''; message.value = 'Mailbox verified. Your application user and profile are stored in this project.';
    emit('changed');
  } catch (e) { if (!disposed) error.value = errorMessage(e); }
  finally { if (!disposed) busy.value = false; }
}
async function saveDataset() {
  if (!dataset.value) return;
  busy.value = true; error.value = '';
  try {
    const record = await application.createOwnedRecord(props.projectId, dataset.value, parseObject(payload.value));
    if (!disposed) { message.value = `Saved record ${record.id}, owned by ${record.app_user_id}. View it in Data explorer.`; emit('changed'); }
  } catch (e) { if (!disposed) error.value = errorMessage(e); }
  finally { if (!disposed) busy.value = false; }
}
async function closeSession() {
  busy.value = true; error.value = '';
  try {
    if (user.value) await application.logoutApplication(props.projectId);
    application.clearToken(); emit('close');
  } catch (e) { error.value = errorMessage(e); }
  finally { busy.value = false; }
}
</script>
<template>
  <Modal title="Test application signup" wide @close="emit('close')">
    <p>This creates a real project customer, not a workspace administrator. Your administrator session stays separate.</p>
    <p v-if="delivery === 'development_file'" class="field-hint">Development delivery: the operator reads <code>.kestrel/otp-outbox.ndjson</code> locally. Codes are never returned by the API. Do not use file delivery in production.</p>
    <p v-else class="field-hint">The verification code will be delivered through your configured SMTP service.</p>
    <p v-if="error" class="error-box" role="alert">{{ error }}</p>
    <p v-if="message" class="signup-message" role="status">{{ message }}</p>
    <form v-if="!receipt && !user" @submit.prevent="send">
      <label>Customer email<input v-model="email" type="email" required autocomplete="email" maxlength="320" /></label>
      <div class="modal-actions"><button class="button primary" :disabled="busy">{{ busy ? 'Sending…' : 'Send signup code' }}</button></div>
    </form>
    <form v-else-if="!user" @submit.prevent="verify">
      <label>Email code<input v-model="code" inputmode="numeric" autocomplete="one-time-code" pattern="[0-9]{6}" minlength="6" maxlength="6" required placeholder="6-digit code" /></label>
      <label>New application password<input v-model="password" type="password" autocomplete="new-password" minlength="12" maxlength="128" required /></label>
      <p class="field-hint">Codes expire after 10 minutes and allow 5 attempts. To resend after 60 seconds, request another code; it replaces the old challenge.</p>
      <div class="modal-actions"><button type="button" class="button secondary" :disabled="busy" @click="send">Resend code</button><button class="button primary" :disabled="busy">Verify & create customer</button></div>
    </form>
    <template v-else>
      <dl class="customer-details"><dt>Email</dt><dd>{{ user.email }}</dd><dt>Application user ID</dt><dd><code>{{ user.id }}</code></dd></dl>
      <form v-if="collections.length" @submit.prevent="saveDataset">
        <label>Owner-scoped collection<select v-model="dataset" @change="payload = JSON.stringify(collection ? sampleData(collection.schema) : {}, null, 2)"><option v-for="item in collections" :key="item.id" :value="item.name">{{ item.name }}</option></select></label>
        <label>Customer record JSON<textarea v-model="payload" rows="6" spellcheck="false" class="json-editor" required></textarea></label>
        <button class="button primary" :disabled="busy">Save user-owned record</button>
      </form>
      <p v-else class="field-hint">Enable a collection for application users to test owner-scoped record storage.</p>
      <div class="modal-actions"><button class="button secondary" :disabled="busy" @click="closeSession">Revoke test sessions & close</button></div>
    </template>
    <p class="field-hint signup-foot">Closing clears this tab's test credentials. A session otherwise expires in 15 minutes; closing alone does not revoke it. Existing verified emails must use the SDK login flow instead of signup.</p>
  </Modal>
</template>
<style scoped>
.signup-message{background:#edf5e7;border:1px solid #d8e4cd;padding:12px;border-radius:6px;font-size:12px;margin:15px 0;overflow-wrap:anywhere}.customer-details{font-size:12px;display:grid;grid-template-columns:1fr 2fr;gap:12px;margin:20px 0}.customer-details dd{margin:0;overflow-wrap:anywhere}.signup-foot{margin-top:18px}
</style>
