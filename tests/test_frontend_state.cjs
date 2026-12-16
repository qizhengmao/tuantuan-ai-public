// Run with: node --test tests/test_frontend_state.cjs
// Exercises real Vue component methods with deliberately reordered network replies.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

function component(filename, storage = new Map()) {
  let definition;
  const context = {
    Vue: { createApp(value) { definition = value; return { use() { return this; }, mount() {} }; } },
    ElementPlus: { ElMessage: { error() {}, success() {} } },
    window: { setTimeout, clearTimeout, setInterval, clearInterval },
    document: { hidden: false }, console: { warn() {} },
    URLSearchParams, AbortController, setTimeout, clearTimeout,
    localStorage: { getItem(key) { return storage.get(key) ?? null; }, setItem(key, value) { storage.set(key, value); } },
  };
  context.window.localStorage = context.localStorage;
  const html = fs.readFileSync(path.join(__dirname, '../web', filename), 'utf8');
  const script = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(match => match[1]).join('\n');
  vm.runInNewContext(script, context, { filename });
  const instance = { ...definition.data(), $refs: {}, $nextTick: callback => Promise.resolve().then(() => callback?.()) };
  for (const [key, method] of Object.entries(definition.methods)) instance[key] = method.bind(instance);
  for (const [key, getter] of Object.entries(definition.computed)) Object.defineProperty(instance, key, { get: getter.bind(instance) });
  instance.refreshIcons = () => {};
  instance._testWindow = context.window;
  return instance;
}

function deferred() {
  let resolve;
  const promise = new Promise(done => { resolve = done; });
  return { promise, resolve };
}

test('unread comes only from current WeChat state, including the selected conversation', async () => {
  const storage = new Map([['wechat-distill-preferences:v1', JSON.stringify({ readIncomingCounts: { '甲': 1 } })]]);
  const app = component('index.html', storage);
  app.loadPreferences(); app.selectedPerson = '甲';
  app.previews = { '甲': { incoming_count: 10000 } };
  app.conversations = [{ id: 'a', key: '甲', unread_count: 6, wechat_state_available: true }];
  assert.equal(app.unreadCount('甲'), null, 'old local baselines cannot manufacture unread');
  app.wechatState = { available: true };
  assert.equal(app.unreadCount('甲'), 6);
  app.loadMessages = async () => true; app.loadGroupMembers = async () => {};
  app.loadLiveAlerts = async () => {}; app.savePreferences = () => {};
  await app.selectPerson('甲');
  assert.equal(app.unreadCount('甲'), 6, 'workbench selection must not mark WeChat read');
  app.conversations[0].unread_count = 0;
  assert.equal(app.unreadCount('甲'), 0);
  for (const value of [null, -1, '9', NaN]) {
    app.conversations[0].unread_count = value;
    assert.equal(app.unreadCount('甲'), null);
  }
  app.conversations[0].unread_count = 6;
  app.conversations[0].wechat_state_available = false;
  assert.equal(app.unreadCount('甲'), null);
});

test('WeChat pins precede source-bound local pins and cannot be cancelled locally', () => {
  const app = component('index.html'); app.csvPath = 'source-a'; app.legacyPinSource = 'source-a';
  app.people = ['甲', '乙', '丙', '丁']; app.wechatState = { available: true };
  app.conversations = app.people.map((key, index) => ({ key, id: `id-${index}`, wechat_state_available: true,
    is_pinned: index < 2, pin_order: index < 2 ? 1 - index : null }));
  app.previews = { '丙': { time: '2026-01-01' }, '丁': { time: '2026-11-03' } };
  app.pinnedPeople = ['丙']; app.migrateLocalPins();
  assert.equal(app.isPinned('丙'), true, 'legacy pin migrates within its original source');
  assert.deepEqual(Array.from(app.filteredPeople), ['乙', '甲', '丙', '丁']);
  app.togglePin('甲'); app.togglePin('甲');
  assert.equal(app.isPinned('甲'), false); assert.equal(app.isWechatPinned('甲'), true);
  app.conversations[2].key = '改名'; app.people[2] = '改名';
  assert.equal(app.isPinned('改名'), true, 'stable ID survives a display-name change');
  app.csvPath = 'source-b';
  assert.equal(app.isPinned('改名'), false, 'local pin never follows a same-name contact in another source');
  app.wechatState = { available: false };
  assert.equal(app.isWechatPinned('甲'), false);
});

test('state-only revisions refresh metadata without reloading message history', async () => {
  const app = component('index.html'); app.lastStatusAt = Date.now(); app.activeTool = 'chat';
  app.selectedPerson = '甲'; app.people = ['甲']; app.conversations = [{ key: '甲', id: 'a' }];
  app.messages = [{ page_key: 'already-loaded' }]; app.csvFingerprint = 'm1:s1'; app.messagesFingerprint = 'm1';
  let messages = 0, metadata = 0, revision = 'm1';
  app.loadMessages = async () => { messages++; return true; }; app.loadGroupMembers = async () => {};
  app.request = async url => {
    if (url.startsWith('/api/live-state')) return { fingerprint: `${revision}:s2`, messages_fingerprint: revision, wechat_state_revision: 's2' };
    assert.ok(url.startsWith('/api/people')); metadata++;
    return { people: ['甲'], conversations: [{ key: '甲', id: 'a', unread_count: 2, is_pinned: true, wechat_state_available: true }], wechat_state: { available: true } };
  };
  await app.autoRefreshTick();
  assert.equal(metadata, 1); assert.equal(messages, 0); assert.equal(app.unreadCount('甲'), 2);
  assert.equal(app.messages[0].page_key, 'already-loaded');
  revision = 'm2'; await app.autoRefreshTick();
  assert.equal(metadata, 2); assert.equal(messages, 1, 'coincident new messages still refresh history');
});

test('avatar failures are isolated by stable identity, source, and image revision', () => {
  const app = component('index.html'); app.csvPath = 'source-a';
  app.conversations = [{ id: 'a', key: '同名 [a]', avatar_url: '/avatar/a?v=1' }, { id: 'b', key: '同名 [b]', avatar_url: '/avatar/a?v=1' }];
  const failedKey = app.conversationAvatarKey('同名 [a]');
  app.avatarLoadFailed({ currentTarget: { dataset: { avatarKey: failedKey } } });
  assert.equal(app.conversationAvatar('同名 [a]'), '');
  assert.equal(app.conversationAvatar('同名 [b]'), '/avatar/a?v=1');
  app.csvPath = 'source-b';
  assert.equal(app.conversationAvatar('同名 [a]'), '/avatar/a?v=1');
  app.csvPath = 'source-a'; app.conversations[0].avatar_url = '/avatar/a?v=2';
  assert.equal(app.conversationAvatar('同名 [a]'), '/avatar/a?v=2');
  const message = { sender: '同名', sender_id: 'sender-a', conversation_id: 'group', sender_avatar_url: '/avatar/member' };
  app.avatarLoadFailed({ currentTarget: { dataset: { avatarKey: app.messageAvatarKey(message) } } });
  assert.equal(app.messageAvatar(message), '');
  assert.equal(app.messageAvatar({ ...message, sender_id: 'sender-b' }), '/avatar/member');
  assert.equal(app.messageAvatar({ sender: '同名', sender_id: 'sender-a' }), '', 'never infer an image from a display name');
});

test('only explicit conversation clicks request native read and badges await metadata confirmation', async () => {
  const app = component('index.html'); app.csvPath = 'source-a'; app.sourceFormat = 'json'; app.activeTool = 'chat';
  app.people = ['甲']; app.selectedPerson = '甲'; app.messages = [{ page_key: 'a-1' }];
  app.wechatState = { available: true, scope: 'verified-source-a' };
  app.conversations = [{ key: '甲', id: 'id-a', unread_count: 4, wechat_state_available: true }];
  let nativeCalls = 0, requestBody; const pending = deferred();
  app._testWindow.pywebview = { api: { mark_wechat_read: body => { nativeCalls++; requestBody = body; return pending.promise; } } };
  app.loadPeople = async options => { assert.equal(options.refreshMessages, false); return true; };
  await app.selectPerson('甲'); assert.equal(nativeCalls, 0, 'automatic selection remains read-only');
  const clicking = app.userSelectPerson('甲'); await Promise.resolve();
  assert.equal(nativeCalls, 1); assert.equal(requestBody.conversation_id, 'id-a');
  assert.equal(requestBody.csv_path, 'source-a'); assert.equal(requestBody.source_format, 'json');
  assert.equal(requestBody.scope, 'verified-source-a');
  assert.equal(app.unreadCount('甲'), 4);
  pending.resolve({ status: 'activated', message: '等待微信确认已读' }); await clicking;
  assert.equal(app.unreadCount('甲'), 4, 'native return cannot fabricate a read confirmation');
  assert.match(app.readSyncStatus, /等待微信/);
  app.conversations[0].unread_count = 0;
  assert.equal(app.readSyncStatus, '微信已确认已读');
});

test('an uncertain native read becomes confirmed only after metadata reports zero without another native action', async () => {
  const app = component('index.html'); app.csvPath = 'source-a';
  app.people = ['甲']; app.selectedPerson = '甲'; app.messages = [{ page_key: 'a-1' }];
  app.wechatState = { available: true, scope: 'verified-source-a' };
  const conversation = { key: '甲', id: 'id-a', unread_count: 1, wechat_state_available: true };
  app.conversations = [conversation];
  let nativeCalls = 0, unread = 1;
  app._testWindow.pywebview = { api: { mark_wechat_read: async () => {
    nativeCalls++;
    return { status: 'unknown', native_action: true, message: '微信会话切换结果待核验' };
  } } };
  app.request = async url => {
    assert.ok(url.startsWith('/api/people'));
    return { people: ['甲'], conversations: [{ ...conversation, unread_count: unread }],
      wechat_state: { available: true, scope: 'verified-source-a' } };
  };
  await app.userSelectPerson('甲');
  assert.equal(app.unreadCount('甲'), 1, 'unknown must not optimistically erase native unread');
  assert.equal(app.readSyncStatus, '微信会话切换结果待核验');
  unread = 0;
  await app.loadPeople({ refreshStatus: false, refreshMessages: false });
  assert.equal(app.unreadCount('甲'), 0);
  assert.equal(app.readSyncStatus, '微信已确认已读');
  assert.equal(nativeCalls, 1, 'metadata confirmation must never repeat the native click');
});

test('avatar completion retries loaded message images without changing identity or source', () => {
  const app = component('index.html');
  app.wechatState = { avatar_scope: 'source-a', avatar_revision: 'v1' };
  const message = { sender_id: 'sender-a', sender_avatar_url: '/api/avatar?identity=sender-a&scope=source-a&v=v1' };
  app.avatarLoadFailed({ currentTarget: { dataset: { avatarKey: app.messageAvatarKey(message) } } });
  assert.equal(app.messageAvatar(message), '');
  app.wechatState.avatar_revision = 'v2';
  assert.equal(app.messageAvatar(message), '/api/avatar?identity=sender-a&scope=source-a&v=v2');
  const foreign = { ...message, sender_avatar_url: '/api/avatar?identity=sender-b&scope=source-b&v=v1' };
  assert.equal(app.messageAvatar(foreign), foreign.sender_avatar_url, 'never retarget another scope');
});

test('native read never follows an obsolete selection or an identity-less conversation', async () => {
  const app = component('index.html'); app.csvPath = 'source-a'; app.selectedPerson = '甲';
  app.conversations = [{ key: '甲', id: 'id-a' }, { key: '乙', id: 'id-b' }];
  let calls = 0; app._testWindow.pywebview = { api: { mark_wechat_read: async () => { calls++; return {}; } } };
  const pending = deferred(); app.selectPerson = () => pending.promise;
  const selecting = app.userSelectPerson('甲'); app.selectedPerson = '乙'; pending.resolve(true); await selecting;
  assert.equal(calls, 0);
  app.selectedPerson = '无身份'; app.selectPerson = async () => true;
  await app.userSelectPerson('无身份'); assert.equal(calls, 0); assert.match(app.readSyncStatus, /缺少稳定身份/);
});

test('legacy automatic meaning requests retain the selected source and message IDs', async () => {
  const app = component('desktop_shell.html'); app.csvPath = 'current.csv'; app.sourceFormat = 'csv';
  app.assistantContext = { available: true, conversation: '甲', text: '内容', fingerprint: 'a', message_ids: ['id-1'] };
  let body; app.request = async (_, options) => { body = JSON.parse(options.body); return {}; };
  await app.analyzeCurrentContext(true);
  assert.equal(body.csv_path, 'current.csv'); assert.equal(body.source_format, 'csv');
  assert.deepEqual(body.message_ids, ['id-1']);
});

test('web polling is single-flight and advances revision only after successful reads', async () => {
  const app = component('index.html');
  const pending = deferred();
  let calls = 0, loads = 0;
  app.activeTool = 'chat'; app.lastStatusAt = Date.now();
  app.request = () => { calls++; return pending.promise; };
  app.loadPeople = async () => { loads++; return loads > 1; };
  const first = app.autoRefreshTick();
  await app.autoRefreshTick();
  assert.equal(calls, 1);
  pending.resolve({ fingerprint: 'r1' });
  await first;
  assert.equal(app.csvFingerprint, '');
  await app.autoRefreshTick();
  assert.equal(app.csvFingerprint, 'r1');
  // A missing status object must not break a later unchanged revision.
  await app.autoRefreshTick();
  assert.equal(app.connectionError, '');
});

test('slow alerts cannot block message revision checks', async () => {
  const app = component('index.html');
  app.lastStatusAt = Date.now();
  app.loadLiveAlerts = () => new Promise(() => {});
  app.request = async () => ({ fingerprint: 'r2' });
  app.loadPeople = async () => true;
  await app.autoRefreshTick();
  assert.equal(app.csvFingerprint, 'r2');
});

test('web rejects previous conversation analysis and alert results', async () => {
  const app = component('index.html');
  app.selectedPerson = '甲'; app.translateText = '测试';
  const translation = deferred();
  app.request = () => translation.promise;
  const analyzing = app.runTranslate();
  app.selectedPerson = '乙'; app.selectionVersion++;
  translation.resolve({ likely_meaning: '仅属于甲' });
  await analyzing;
  assert.equal(app.translateObject, null);
  const alerts = deferred(); app.request = () => alerts.promise;
  const loading = app.loadLiveAlerts({ silent: true });
  app.selectedPerson = '丙';
  alerts.resolve({ items: [{ conversation: '乙' }] });
  await loading;
  assert.equal(app.liveAlerts.length, 0);
});

test('refresh preserves older history cursor and appends new messages', async () => {
  const app = component('index.html');
  app.selectedPerson = '甲';
  app.messages = [1, 2, 3].map(id => ({ page_key: String(id), content: String(id) }));
  app.olderMessageCursor = 'oldest'; app.hasOlderMessages = true;
  app.request = async () => ({ messages: [{ page_key: '3' }, { page_key: '4' }], total: 9, next_cursor: 'recent', has_more: true });
  app.markConversationRead = () => {};
  await app.loadMessages({ keepPosition: true, silent: true });
  assert.equal(app.messages.map(item => item.page_key).join(','), '1,2,3,4');
  assert.equal(app.olderMessageCursor, 'oldest');
});

test('desktop context replies arriving out of order cannot switch back to an old person', async () => {
  const app = component('desktop_shell.html');
  const old = deferred(), recent = deferred();
  let count = 0;
  app.request = () => ++count === 1 ? old.promise : recent.promise;
  const oldRead = app.refreshAssistantContext();
  const newRead = app.refreshAssistantContext();
  recent.resolve({ available: true, fingerprint: 'new', conversation: '乙', text: '新的消息' });
  await newRead;
  old.resolve({ available: true, fingerprint: 'old', conversation: '甲', text: '旧的消息' });
  await oldRead;
  assert.equal(app.assistantContext.conversation, '乙');
  assert.equal(app.personQuery, '乙');
});

test('unrelated activity preserves current desktop analysis and failed context reads retry', async () => {
  const app = component('desktop_shell.html');
  app.assistantContext = { available: true, conversation: '甲', fingerprint: 'same' };
  const result = { likely_meaning: '已完成' }; app.meaningResult = result;
  let fail = true;
  app.request = async url => {
    if (url.includes('live-state')) return { fingerprint: 'file-update', capture: { mode: 'partial_summary' } };
    if (fail) throw new Error('temporary');
    return { ...app.assistantContext };
  };
  await app.pollAssistant();
  assert.equal(app.liveFingerprint, '');
  assert.equal(app.meaningResult, result);
  fail = false;
  await app.pollAssistant();
  assert.equal(app.liveFingerprint, 'file-update');
  assert.equal(app.meaningResult, result);
  assert.match(app.assistantPresence, /仅会话摘要/);
});

test('desktop manual analysis and feedback cannot be assigned to the live person', async () => {
  const app = component('desktop_shell.html');
  app.manualMode = true; app.personQuery = '手动对象'; app.meaningText = '手动内容';
  app.csvPath = 'data/manual-source.json'; app.sourceFormat = 'json';
  app.assistantContext = { conversation: '实时对象', speaker: '实时发送者', text: '实时内容' };
  let body;
  app.request = async (_, options) => { body = JSON.parse(options.body); return {}; };
  await app.recordReply({ text: '回复', label: '备选' }, 'copied');
  assert.equal(body.conversation, '手动对象');
  assert.equal(body.source_text, '手动内容');
  assert.equal(body.csv_path, 'data/manual-source.json');
  assert.equal(body.source_format, 'json');
  assert.equal('sender_id' in body, false);
  assert.equal(app.assistantTitle, '手动对象');
  const pending = deferred(); app.request = () => pending.promise;
  const analyzing = app.analyzeMeaning();
  app.personQuery = '已切换';
  pending.resolve({ likely_meaning: '旧结果' });
  await analyzing;
  assert.equal(app.meaningResult, null);
});

test('desktop target detection ignores an earlier pasted message', async () => {
  const app = component('desktop_shell.html');
  const pending = deferred(); app.request = () => pending.promise;
  app.meaningText = '先前的消息';
  const resolving = app.resolveTarget(app.meaningText);
  app.meaningText = '新的消息';
  pending.resolve({ matched: true, person: '先前对象', speaker: '先前对象' });
  await resolving;
  assert.equal(app.personQuery, '');
});

test('web group member changes invalidate pending analysis', async () => {
  const app = component('index.html');
  app.selectedPerson = '项目群'; app.groupMember = '甲'; app.translateText = '测试';
  const pending = deferred(); app.request = () => pending.promise;
  const analyzing = app.runTranslate();
  app.groupMember = '乙'; app.invalidateAnalysis();
  pending.resolve({ likely_meaning: '甲的含义' });
  await analyzing;
  assert.equal(app.translateObject, null);
});

test('retained assets ignore a response for an old filter', async () => {
  const app = component('index.html');
  const old = deferred(), recent = deferred(); let count = 0;
  app.request = () => ++count === 1 ? old.promise : recent.promise;
  const previous = app.loadRetention();
  app.retentionKind = 'voice'; const current = app.loadRetention();
  recent.resolve({ items: [{ id: 'voice-current' }], total: 1 }); await current;
  old.resolve({ items: [{ id: 'old-image' }], total: 1 }); await previous;
  assert.equal(app.retainedItems[0].id, 'voice-current');
});

test('people refresh follows the selected stable ID when a duplicate name changes its label', async () => {
  const app = component('index.html');
  app.selectedPerson = 'Friend';
  app.people = ['Friend'];
  app.conversations = [{ id: 'id-1', key: 'Friend', name: 'Friend' }];
  app.messages = [{ page_key: 'old-message', content: 'id-1 only' }];
  let nextPeople = {
    people: ['Friend [id-2]', 'Friend [id-1]'],
    conversations: [{ id: 'id-2', key: 'Friend [id-2]', name: 'Friend' }, { id: 'id-1', key: 'Friend [id-1]', name: 'Friend' }],
  };
  app.request = async url => url.startsWith('/api/people') ? nextPeople : { messages: [], members: [], items: [] };
  await app.loadPeople({ refreshStatus: false });
  assert.equal(app.selectedPerson, 'Friend [id-1]');
  assert.equal(app.selectedConversationInfo.id, 'id-1');
  assert.equal(app._conversationCache.size, 0, 'the old label must not retain another identity’s messages');
  nextPeople = { people: ['Friend [id-1]'], conversations: [{ id: 'id-2', key: 'Friend [id-1]', name: 'Friend' }] };
  await app.loadPeople({ refreshStatus: false });
  assert.equal(app.selectedPerson, '', 'disappearing ID must not follow a reused display label');
});

for (const filename of ['index.html', 'desktop_shell.html']) {
  test(`${filename}: readable full messages alone never imply live updates`, () => {
    const app = component(filename);
    app.captureStatus = { mode: 'full_messages', running: true, readable_shards: 9 };
    const label = () => filename === 'index.html' ? app.dataStatusLabel : app.captureHealthLabel;
    assert.equal(app.captureFreshness, 'waiting');
    assert.match(label(), /等待新消息确认/);
    app.captureStatus.freshness_state = 'waiting';
    assert.equal(app.captureFreshness, 'waiting');
    app.captureStatus.freshness_state = 'live';
    assert.equal(app.captureFreshness, 'live');
    assert.match(label(), /已确认收到新消息/);
    app.captureStatus.source_changed = true;
    assert.equal(app.captureFreshness, 'live', 'verified new-source messages can confirm the source switch');
    assert.match(label(), /已切换当前微信数据位置/);
    if (filename === 'index.html') {
      app.sourceStatus = { source_stale: true };
      assert.equal(app.dataStale, false, 'old export status cannot override a verified new source');
    }
    app.captureStatus.freshness_state = 'stale';
    assert.equal(app.captureFreshness, 'stale');
    assert.match(label(), /尚未读到最新消息/);
    app.captureStatus.last_error = '当前来源无法读取';
    assert.equal(app.captureFreshness, 'unavailable');
    assert.match(label(), /采集异常/);
  });

  test(`${filename}: source and observed message timestamps remain distinct`, () => {
    const app = component(filename);
    app.captureStatus = {
      mode: 'full_messages', running: true, freshness_state: 'stale', readable_shards: 9,
      source_latest_at: '2026-11-03T10:02:00+08:00',
      observed_message_latest_at: '2026-09-09T18:15:00+08:00',
    };
    const detail = filename === 'index.html' ? app.dataStatusDetail : app.captureTimeDetail;
    assert.match(detail, /来源更新：2026\/11\/03 10:02:00/);
    assert.match(detail, /最新消息：2026\/09\/09 18:15:00/);
    assert.equal(app.captureFreshness, 'stale');
    app.captureStatus = { mode: 'full_messages', running: true, freshness_state: 'live', readable_shards: 0 };
    assert.equal(app.captureFreshness, 'unavailable', 'zero readable current data cannot be healthy');
  });
}

test('sending snapshots the selected identity and never clears another conversations draft', async () => {
  const app = component('index.html');
  app.conversations = [{ id: 'id-a', key: '甲' }, { id: 'id-b', key: '乙' }];
  app.selectedPerson = '甲'; app.draftMessage = '甲的回复';
  app.desktopSendCapabilities = { supports_draft: true, supports_send: true };
  const pending = deferred(); let sent;
  app._testWindow.pywebview = { api: { send_wechat_text: body => { sent = body; return pending.promise; } } };
  const operation = app.performDraftAction('send', 'synthetic-preview');
  assert.equal(sent.conversation_id, 'id-a');
  assert.equal(sent.text, '甲的回复');
  app.selectedPerson = '乙'; app.draftMessage = '乙的回复';
  pending.resolve({ ok: true, status: 'observed', message: '本机已回显' });
  await operation;
  assert.equal(app.draftMessage, '乙的回复');
});

test('unknown send result preserves text and cannot be automatically retried', async () => {
  const app = component('index.html');
  app.conversations = [{ id: 'id-a', key: '甲' }]; app.selectedPerson = '甲'; app.draftMessage = '回复';
  app.desktopSendCapabilities = { supports_draft: true, supports_send: true };
  let sends = 0;
  app._testWindow.pywebview = { api: { send_wechat_text: async () => { sends++; return { status: 'unknown', attempt_id: 'attempt-a' }; } } };
  await app.performDraftAction('send', 'synthetic-preview');
  await app.performDraftAction('send', 'synthetic-preview');
  assert.equal(sends, 1);
  assert.equal(app.draftMessage, '回复');
  assert.equal(app.submittedDrafts[app.currentDraftKey].attemptId, 'attempt-a');
});

test('message events trigger the existing guarded refresh without initiating sends', () => {
  const app = component('index.html'); let listener, refreshes = 0;
  app._testWindow.EventSource = class { addEventListener(type, callback) { assert.equal(type, 'messages'); listener = callback; } };
  app.autoRefreshTick = () => { refreshes++; };
  app.startEventStream(); listener();
  assert.equal(refreshes, 1);
  app.loadingMessages = true; listener();
  app.loadingMessages = false; app.autoRefresh = false; listener();
  assert.equal(refreshes, 1);
});

test('pending and observed send guards survive page recreation without storing draft text', async () => {
  const storage = new Map(), pending = deferred(); let sends = 0;
  const setup = () => {
    const app = component('index.html', storage);
    app.conversations = [{ id: 'id-a', key: '甲' }]; app.selectedPerson = '甲'; app.draftMessage = '私有草稿';
    app.desktopSendCapabilities = { supports_draft: true, supports_send: true };
    app._testWindow.pywebview = { api: { send_wechat_text: () => { sends++; return pending.promise; } } };
    return app;
  };
  const first = setup(); const sending = first.performDraftAction('send', 'synthetic-preview');
  assert.equal(sends, 1);
  await setup().performDraftAction('send', 'synthetic-preview');
  assert.equal(sends, 1, 'persist before invoking the native bridge');
  pending.resolve({ status: 'observed' }); await sending;
  await setup().performDraftAction('send', 'synthetic-preview');
  assert.equal(sends, 1, 'observed is also protected from accidental re-send');
  assert.equal([...storage.values()].some(value => value.includes('私有草稿')), false);
});

test('media results stay attached to their original message and conversation', async () => {
  const app = component('index.html'), pending = deferred();
  const message = { message_id: 'media-a', type: 'image' };
  app.selectedPerson = '甲';
  app.request = async url => url === '/api/media-analysis' ? { id: 'job-a', status: 'queued' } : pending.promise;
  await app.analyzeMediaMessage(message);
  app.selectedPerson = '乙';
  pending.resolve({ status: 'completed', results: [{ message_id: 'media-a', status: 'partial', text: '提取到的文字', confidence: null, warnings: ['OCR可能有误'] }] });
  await new Promise(resolve => setTimeout(resolve, 0));
  assert.equal(app.mediaState(message), null);
  app.selectedPerson = '甲';
  assert.equal(app.mediaState(message).result.text, '提取到的文字');
  assert.match(app.mediaStateLabel(app.mediaState(message)), /未能完整/);
});

test('failed media jobs retain the actual failure reason without fabricated content', async () => {
  const app = component('index.html'); app.selectedPerson = '甲';
  const message = { message_id: 'media-unavailable', type: 'voice' }, key = app.mediaKey(message);
  app.mediaJobs[key] = { status: 'queued', jobId: 'job-fail', messageId: message.message_id };
  app.request = async () => ({ status: 'failed', error: '本机未安装该语种的识别组件' });
  await app.pollMediaJob(key, 'job-fail');
  assert.equal(app.mediaState(message).result, undefined);
  assert.match(app.mediaState(message).error, /未安装/);
});

test('media defaults local and visual upload requires both explicit choice and configured capability', async () => {
  const app = component('index.html'); app.selectedPerson = '甲'; app.csvPath = 'data/imported.json'; const requests = [];
  app.request = async (url, options) => { requests.push(JSON.parse(options.body)); return { id: `job-${requests.length}` }; };
  app.pollMediaJob = () => {};
  await app.analyzeMediaMessage({ message_id: 'local-image' });
  assert.equal(requests[0].use_vision, false);
  assert.equal(requests[0].csv_path, 'data/imported.json', 'media analysis must read the same source as the visible chat');
  await app.analyzeMediaMessage({ message_id: 'disabled-image' }, true);
  assert.equal(requests.length, 1);
  app.mediaCapabilities = { visual_description_configured: true };
  await app.analyzeMediaMessage({ message_id: 'chosen-image' }, true);
  assert.equal(requests[1].use_vision, true);
  assert.equal(requests[1].csv_path, 'data/imported.json', 'visual upload cannot fall back to another source');
});

test('reply and meaning analysis carry selected stable IDs from the visible source', async () => {
  const app = component('index.html'); app.selectedPerson = '甲'; app.csvPath = 'data/selected-source.csv';
  app.messages = [
    { message_id: 'old-image', page_key: 'old-page', sender: '甲', type: 'image', content: '[图片]' },
    { message_id: 'not-selected', page_key: 'recent-page', sender: '甲', type: 'text', content: '最近无关内容' },
    { message_id: '', page_key: 'no-id', sender: '甲', type: 'text', content: '历史导入文字' },
  ];
  app.selectedMessageKeys = ['old-page', 'no-id'];
  app.mediaJobs[app.mediaKey(app.messages[0])] = { result: { text: '客户端提取正文不能作为可信服务端证据' } };
  app.myPersonaExists = true; app.myProfileResult = '旧来源画像正文'; app.profileResult = '旧对方画像正文';
  const requests = [];
  app.request = async (url, options) => { requests.push({ url, body: JSON.parse(options.body) }); return {}; };
  await app.runChat(); await app.runTranslate();
  assert.deepEqual(requests.map(item => item.url), ['/api/chat', '/api/translate']);
  for (const { body } of requests) {
    assert.deepEqual(body.message_ids, ['old-image']);
    assert.equal(body.csv_path, 'data/selected-source.csv');
    assert.equal(JSON.stringify(body).includes('客户端提取正文'), false);
    assert.equal(JSON.stringify(body).includes('画像正文'), false, 'cached personas are display data and must not be submitted as context');
  }
});

test('recipient preview never sends until explicit confirmation and rejects changed draft', async () => {
  const app = component('index.html');
  app.conversations = [{ id: 'id-a', key: '甲' }]; app.selectedPerson = '甲'; app.draftMessage = '待确认草稿';
  app.desktopSendCapabilities = { supports_draft: true, supports_send: true }; let sends = 0;
  app._testWindow.pywebview = { api: {
    preview_wechat_send: async () => ({ ok: true, preview_id: 'preview-a', conversation_id: 'id-a', image: 'data:image/png;base64,synthetic' }),
    send_wechat_text: async () => { sends++; return { status: 'observed' }; },
  } };
  await app.prepareDraftSend();
  assert.equal(app.sendPreviewOpen, true); assert.equal(sends, 0);
  app.draftMessage = '已修改'; await app.confirmDraftSend(); assert.equal(sends, 0);
  await app.prepareDraftSend(); await app.confirmDraftSend(); assert.equal(sends, 1);
});

test('media notices never claim background work for missing, failed, or deferred evidence', () => {
  const app = component('index.html');
  for (const status of ['queued', 'running']) assert.match(app.mediaEvidenceNotice([{ status: 'pending', metadata: { background_status: status } }]), /仍在后台识别/);
  for (const status of ['unavailable', 'failed', 'deferred', undefined]) {
    const notice = app.mediaEvidenceNotice([{ status: 'pending', metadata: { background_status: status } }]);
    assert.match(notice, /先查看或识别附件/);
    assert.doesNotMatch(notice, /仍在后台/);
  }
  assert.equal(app.mediaEvidenceNotice([{ status: 'ready' }]), '');
});

test('my persona reads follow the current source and ignore an older response', async () => {
  const app = component('index.html'), previous = deferred(), current = deferred(); const urls = [];
  app.csvPath = 'data/old.csv'; app.myPersonaExists = true; app.myProfileResult = 'old cached display';
  app.request = url => { urls.push(url); return urls.length === 1 ? previous.promise : current.promise; };
  const oldRead = app.loadMyPersona();
  app.csvPath = 'data/new.csv'; const newRead = app.loadMyPersona();
  assert.equal(app.myPersonaExists, false); assert.equal(app.myProfileResult, '');
  current.resolve({ exists: false, legacy_exists: true, message: '旧报告需更新来源', persona: {} }); await newRead;
  previous.resolve({ exists: true, persona: { overview: '另一来源的画像' } }); await oldRead;
  assert.deepEqual(urls, ['/api/my-persona?csv_path=data%2Fold.csv', '/api/my-persona?csv_path=data%2Fnew.csv']);
  assert.equal(app.myPersonaExists, false); assert.equal(app.myProfileResult, '');
  assert.equal(app.myPersonaNotice, '旧报告需更新来源');
});

test('persona generation for an older source cannot mark the new source ready', async () => {
  const app = component('index.html'), oldGeneration = deferred();
  app.csvPath = 'data/old.csv';
  app.request = async (url, options) => options?.method === 'POST' ? oldGeneration.promise : { exists: false, persona: {}, message: '当前来源无画像' };
  const generation = app.runMyPersona();
  app.csvPath = 'data/new.csv'; await app.loadMyPersona();
  oldGeneration.resolve({ persona: { overview: '旧来源生成结果' } }); await generation;
  assert.equal(app.myPersonaExists, false); assert.equal(app.myProfileResult, '');
  assert.equal(app.myPersonaNotice, '当前来源无画像');
});
