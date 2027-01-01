/** 并发在途去重：合并首页 Dashboard 与任务中心按钮同一帧发起的 listAgentTasks 请求。 */
import { listAgentTasks, type AgentTask } from "@/lib/api";

let inflightTasksPromise: Promise<AgentTask[]> | null = null;

export function fetchRecentAgentTasks(limit?: number): Promise<AgentTask[]> {
  if (inflightTasksPromise) {
    return inflightTasksPromise;
  }
  const req = (
    limit !== undefined ? listAgentTasks(undefined, limit) : listAgentTasks()
  ).finally(() => {
    if (inflightTasksPromise === req) {
      inflightTasksPromise = null;
    }
  });
  inflightTasksPromise = req;
  return req;
}
