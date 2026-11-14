<script setup lang="ts">
import { onMounted, ref, watch } from 'vue'
const props = defineProps<{ sessionId: string }>()
const emit = defineEmits<{ close: [] }>()
type Memory = { id: string; content: string; source_turn: number; updated_at: string }
const items = ref<Memory[]>([])
const scope = ref('session')
const enabled = ref(true)
const content = ref('')
const editing = ref('')
const error = ref('')
const busy = ref(false)
const page = ref(0)
async function load() {
  try {
    const r = await fetch(`/api/sessions/${props.sessionId}/memories?offset=${page.value * 50}`)
    const body = await r.json()
    if (!r.ok) throw new Error(body.detail)
    items.value = body.items; scope.value = body.scope; enabled.value = body.enabled
  } catch (e) { error.value = String(e) }
}
async function save(action: string, memory_id = '', text = '') {
  busy.value = true; error.value = ''
  try {
    const r = await fetch(`/api/sessions/${props.sessionId}/memories`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action, memory_id, content: text }),
    })
    const body = await r.json()
    if (!r.ok) throw new Error(body.detail)
    if (body.status === 'not_found') throw new Error('该条记忆已不存在，请刷新')
    content.value = ''; editing.value = ''; await load()
  } catch (e) { error.value = String(e) }
  finally { busy.value = false }
}
watch(() => props.sessionId, () => { page.value = 0; void load() })
onMounted(load)
</script>
<template>
  <div class="memory-shade" @click.self="emit('close')">
    <section class="memory-panel" role="dialog" aria-modal="true" aria-labelledby="memory-heading">
      <header><h2 id="memory-heading">管理记忆</h2><button @click="emit('close')">关闭</button></header>
      <p>{{ scope === 'user' ? '本机个人记忆：新建聊天也可使用。' : '会话记忆：仅当前聊天可使用。' }}</p>
      <p>只保存偏好和约定。删除后不再召回，但聊天记录仍可能包含原文；清除原文还需删除相关聊天。</p>
      <p v-if="!enabled">记忆已停用，仍可查看和清空已有条目。</p>
      <p v-if="error" role="alert">{{ error }}</p>
      <form @submit.prevent="save(editing ? 'update' : 'create', editing, content)">
        <label for="memory-content">{{ editing ? '修改记忆' : '新增记忆' }}</label>
        <textarea id="memory-content" v-model="content" maxlength="2000" rows="3" required />
        <button :disabled="busy || !enabled || !content.trim()">保存</button>
        <button v-if="editing" type="button" @click="editing = ''; content = ''">取消修改</button>
      </form>
      <p v-if="!items.length">暂无记忆</p>
      <article v-for="item in items" :key="item.id">
        <p>{{ item.content }}</p><small>来源第 {{ item.source_turn }} 轮 · {{ item.updated_at }}</small>
        <div><button :disabled="busy || !enabled" @click="editing = item.id; content = item.content">修改</button>
        <button :disabled="busy || !enabled" @click="save('delete', item.id)">删除</button></div>
      </article>
      <footer>
        <button :disabled="page === 0 || busy" @click="page--; load()">上一页</button>
        <span>第 {{ page + 1 }} 页</span>
        <button :disabled="items.length < 50 || busy" @click="page++; load()">下一页</button>
        <button :disabled="busy" @click="save('clear')">清空当前范围的全部记忆</button>
      </footer>
    </section>
  </div>
</template>
<style scoped>
.memory-shade { position: fixed; inset: 0; z-index: 100; background: #0007; display: grid; place-items: center; padding: 16px; }
.memory-panel { background: white; color: #172033; border-radius: 16px; padding: 24px; width: min(640px, 100%); max-height: 88vh; overflow: auto; }
header, footer { display: flex; align-items: center; gap: 12px; justify-content: space-between; flex-wrap: wrap; }
textarea { display: block; width: 100%; margin: 8px 0; }
article { padding: 12px 0; border-bottom: 1px solid #ddd; }
article p { white-space: pre-wrap; overflow-wrap: anywhere; }
button { padding: 8px 12px; margin: 4px; cursor: pointer; }
small { color: #586174; }
</style>
