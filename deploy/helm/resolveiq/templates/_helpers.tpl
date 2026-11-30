{{- define "riq.labels" -}}
app.kubernetes.io/part-of: resolveiq
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ .Chart.Name }}-{{ .Chart.Version }}
{{- end }}

{{- define "riq.selector" -}}
app.kubernetes.io/name: {{ . }}
app.kubernetes.io/part-of: resolveiq
{{- end }}

{{- define "riq.image" -}}
{{ index . 0 }}:{{ (index . 1).Values.imageTag }}
{{- end }}

{{- define "riq.secret" -}}
- name: {{ index . 0 }}
  valueFrom: {secretKeyRef: {name: {{ (index . 1).Values.secretName }}, key: {{ index . 0 }}}}
{{- end }}

{{/* Non-root, no extra capabilities: every container we build. */}}
{{- define "riq.podSecurity" -}}
securityContext:
  runAsNonRoot: true
  runAsUser: 10001
  runAsGroup: 10001
  fsGroup: 10001
  seccompProfile: {type: RuntimeDefault}
{{- end }}

{{- define "riq.containerSecurity" -}}
securityContext:
  allowPrivilegeEscalation: false
  capabilities: {drop: ["ALL"]}
{{- end }}

{{/* Env for the gateway image (gateway, worker, notifier): config + app-role DB + services. */}}
{{- define "riq.appEnv" -}}
envFrom:
  - configMapRef: {name: resolveiq-config}
env:
{{ include "riq.secret" (list "RIQ_APP_DB_PASSWORD" .) | indent 2 }}
  - name: APP_DATABASE_URL
    value: "postgresql://$(RIQ_APP_DB_USER):$(RIQ_APP_DB_PASSWORD)@postgres:5432/$(POSTGRES_DB)"
  - {name: REDIS_URL, value: "redis://redis:6379/0"}
  - {name: MOCK_BANK_URL, value: "http://mock-bank:8000"}
  - {name: ML_SERVICE_URL, value: "http://ml-service:8000"}
{{ include "riq.secret" (list "DEDUP_HASH_KEY" .) | indent 2 }}
{{ include "riq.secret" (list "WEBHOOK_SECRET" .) | indent 2 }}
{{- end }}

{{/* Liveness for loop processes: the heartbeat file must be younger than 180 s. */}}
{{- define "riq.heartbeatProbes" -}}
livenessProbe:
  exec: {command: ["sh", "-c", "test $(( $(date +%s) - $(stat -c %Y /tmp/riq-heartbeat) )) -lt 180"]}
  timeoutSeconds: 5
  initialDelaySeconds: 90
  periodSeconds: 20
  failureThreshold: 3
readinessProbe:
  exec: {command: ["test", "-f", "/tmp/riq-heartbeat"]}
  timeoutSeconds: 5
  initialDelaySeconds: 5
  periodSeconds: 10
{{- end }}
