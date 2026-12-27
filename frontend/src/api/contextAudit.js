import http from './http'

// 上下文审计（feat/context-audit）：生成链路自动落库，这里只做只读查询
export const contextAuditApi = {
  list: (projectId, params) => http.get(`/projects/${projectId}/context-audits`, { params }),
  get: (auditId) => http.get(`/context-audits/${auditId}`),
}
