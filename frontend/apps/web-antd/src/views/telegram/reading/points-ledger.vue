<script setup lang="ts">
import type { TableColumnsType } from 'ant-design-vue';

import type { TelegramReadingPointEntry } from '#/api/telegram-reading';

import { watch } from 'vue';

import { Alert, Button, Card, Pagination, Table, Tag } from 'ant-design-vue';

import { BotApiError, botApiErrorMessage } from '#/api/bot-api-error';
import { getTelegramReadingPointsApi } from '#/api/telegram-reading';

import { formatCommerceTime } from '../commerce/commerce-display';
import { useLatestList } from '../use-latest-list';

const props = defineProps<{ botId: number }>();
const columns: TableColumnsType<TelegramReadingPointEntry> = [
  { title: '记录时间', dataIndex: 'created_at', width: 180 },
  { title: 'Telegram 用户 ID', dataIndex: 'telegram_user_id', width: 190 },
  { title: '类型', dataIndex: 'kind', width: 110 },
  { title: '积分变动', dataIndex: 'delta', align: 'right', width: 100 },
  {
    title: '变动后余额',
    dataIndex: 'balance_after',
    align: 'right',
    width: 110,
  },
  { title: '签到归属日', dataIndex: 'checkin_date', width: 140 },
  { title: '兑换后到期时间', dataIndex: 'expires_at', width: 180 },
];

const { clear, failure, items, load, loading, pagination } =
  useLatestList<TelegramReadingPointEntry>(
    async (params, signal) => {
      const bot = props.botId;
      const result = await getTelegramReadingPointsApi(
        { ...params, bot },
        signal,
      );
      if (result.results.some((row) => row.bot !== bot)) {
        throw new BotApiError(
          undefined,
          '积分流水与所选机器人不一致，请重新加载。',
        );
      }
      return result;
    },
    {
      isInvalidPage: (error) =>
        error instanceof BotApiError && error.status === 404,
    },
  );

function changePage(page: number) {
  pagination.page = page;
  void load();
}

watch(
  () => props.botId,
  (_, __, cleanup) => {
    cleanup(clear);
    changePage(1);
  },
  { immediate: true },
);
</script>

<template>
  <Card>
    <div class="management-toolbar mb-4">
      <p class="m-0 text-sm text-muted-foreground">
        汇总当前机器人全部频道的积分流水。时间按北京时间显示，每天 04:00
        重置签到。
      </p>
      <Button :loading="loading" @click="load">刷新流水</Button>
    </div>
    <Alert
      v-if="failure && !loading"
      :message="botApiErrorMessage(failure.cause, '积分流水加载失败。')"
      show-icon
      type="error"
    >
      <template #action>
        <Button size="small" @click="load">重试</Button>
      </template>
    </Alert>
    <template v-else>
      <Table
        aria-label="积分流水"
        :columns="columns"
        :data-source="items"
        :loading="loading"
        :locale="{ emptyText: loading ? '正在加载积分流水…' : '暂无积分流水' }"
        :pagination="false"
        row-key="id"
        :scroll="{ x: 1010 }"
      >
        <template #bodyCell="{ column, text }">
          <template v-if="column.dataIndex === 'kind'">
            <Tag v-if="text === 'checkin'" color="green">签到</Tag>
            <Tag v-else-if="text === 'redeem'" color="blue">兑换订阅</Tag>
            <Tag v-else>未知</Tag>
          </template>
          <template v-else-if="column.dataIndex === 'delta'">
            <strong class="tabular-nums">
              {{ text > 0 ? '+' : '' }}{{ text }}
            </strong>
          </template>
          <template v-else-if="column.dataIndex === 'checkin_date'">
            {{ text ?? '—' }}
          </template>
          <template
            v-else-if="
              column.dataIndex === 'created_at' ||
              column.dataIndex === 'expires_at'
            "
          >
            {{ text ? formatCommerceTime(text, 'YYYY-MM-DD HH:mm:ss') : '—' }}
          </template>
        </template>
      </Table>
      <Pagination
        class="mt-4 flex flex-wrap justify-end"
        :current="pagination.page"
        :page-size="pagination.pageSize"
        :total="pagination.total"
        :show-size-changer="false"
        :disabled="loading"
        hide-on-single-page
        @change="changePage"
      />
    </template>
  </Card>
</template>
