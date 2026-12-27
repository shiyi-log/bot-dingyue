<script lang="ts" setup>
import type { WorkerRow } from '#/api/network-control';

import { computed } from 'vue';
import { RouterLink } from 'vue-router';

import { LOGIN_PATH } from '@vben/constants';
import { RotateCw } from '@vben/icons';

import { Alert, Button, Card, Empty, Tag } from 'ant-design-vue';

import { observedWorker } from '#/api/network-control';
import { useAuthStore } from '#/store';

import NetworkOptions from './NetworkOptions.vue';
import { useNetworkControls } from './use-network-controls';

const auth = useAuthStore();

const {
  allowed,
  canManage,
  loading,
  loadError,
  refresh,
  refreshedAt,
  snapshot,
} = useNetworkControls();

const workers = computed(() => {
  const data = snapshot.value;
  return (
    data?.workers.map(({ key, label }) => ({
      key,
      label,
      observation: observedWorker(data, key),
    })) ?? []
  );
});

const states = {
  error: ['异常', 'error'],
  running: ['运行中', 'success'],
  stale: ['心跳已过期', 'error'],
  stopped: ['已停止', 'default'],
  unknown: ['未知', 'default'],
  waiting: ['等待就绪', 'warning'],
} satisfies Record<WorkerRow['state'], [string, string]>;
const time = new Intl.DateTimeFormat('zh-CN', {
  dateStyle: 'short',
  hour12: false,
  timeStyle: 'medium',
  timeZone: 'Asia/Shanghai',
});

function timestamp(value: null | string) {
  const date = value ? Date.parse(value) : Number.NaN;
  return Number.isFinite(date) ? time.format(date) : '暂无记录';
}
</script>

<template>
  <div class="task-status">
    <Card>
      <template #title>
        <div class="management-toolbar">
          <h2>后台任务状态</h2>
          <div class="management-toolbar-actions">
            <span v-if="refreshedAt" class="meta">
              最近刷新 {{ timestamp(refreshedAt) }}（北京时间）
            </span>
            <Button :loading="loading" :disabled="!allowed" @click="refresh()">
              <template #icon>
                <RotateCw :size="15" aria-hidden="true" />
              </template>
              刷新状态
            </Button>
          </div>
        </div>
      </template>
      <Alert
        v-if="!allowed"
        message="当前账号无运行设置权限，请联系管理员核对。"
        show-icon
        type="error"
      />
      <Alert
        v-else-if="loadError"
        :message="loadError"
        show-icon
        type="error"
      />
      <p v-else-if="!snapshot || !refreshedAt" role="status">
        正在读取后台任务状态…
      </p>
      <template v-else>
        <p class="meta">任务状态每 5 秒自动刷新。</p>
        <p v-if="!canManage" class="mt-3">
          当前为只读模式。仅员工超级管理员可管理节点与通知参数。
          <RouterLink
            v-if="auth.session?.local_access"
            :to="{
              path: LOGIN_PATH,
              query: { redirect: '/admin/settings?tab=network' },
            }"
          >
            登录员工超级管理员账号
          </RouterLink>
        </p>
        <section
          v-for="({ key, label, observation }, index) in workers"
          :key="[key, index].join('-')"
          class="entry"
        >
          <div>
            <h3>{{ label }}</h3>
            <template v-if="observation">
              <p v-if="observation.detail">{{ observation.detail }}</p>
              <p v-if="observation.required !== false" class="meta">
                最近心跳 {{ timestamp(observation.heartbeat_at) }}
              </p>
            </template>
            <p v-else>任务状态与心跳信息不一致，请刷新核对。</p>
          </div>
          <Tag v-if="!observation" color="warning">状态未知</Tag>
          <Tag v-else-if="observation.required === false">无需调度</Tag>
          <Tag v-else :color="states[observation.state][1]">
            {{ states[observation.state][0] }}
          </Tag>
        </section>
        <Empty
          v-if="workers.length === 0"
          description="暂无任务心跳，运行状态未知"
        />
      </template>
    </Card>
    <NetworkOptions
      v-if="canManage"
      :can-manage="canManage"
      @saved="refresh()"
    />
  </div>
</template>

<style scoped>
.task-status {
  display: grid;
  gap: 1.25rem;
  font-variant-numeric: tabular-nums;
}

.task-status :is(h2, h3, p) {
  margin: 0;
  font-size: inherit;
  overflow-wrap: anywhere;
}

.task-status h3 {
  font-size: 1rem;
  font-weight: 600;
}

.task-status .meta {
  font-size: 0.8125rem;
  font-weight: 400;
  color: var(--management-secondary);
}

.entry {
  display: flex;
  gap: 1rem;
  align-items: center;
  justify-content: space-between;
  padding-block: 1rem;
}

.entry + .entry {
  border-top: 1px solid var(--management-divider);
}

.entry p {
  margin-top: 0.25rem;
}
</style>
