{{/* Canary unless told otherwise. Workers have no traffic to shift, so they roll. */}}
{{- define "idp-service.strategy" -}}
{{- if eq .Values.workload "worker" }}{{ .Values.strategy | default "rolling" }}{{ else }}{{ .Values.strategy | default "canary" }}{{ end }}
{{- end }}
{{/* Rollouts judge a release while it happens. Deployments are judged afterwards by the platform. */}}
{{- define "idp-service.kind" -}}
{{- if has (include "idp-service.strategy" .) (list "canary" "bluegreen") }}Rollout{{ else }}Deployment{{ end }}
{{- end }}
{{/* A changed secret has a new name, so it reaches a service through a release and never by surprise. */}}
{{- define "idp-service.secretName" -}}
{{ .root.Release.Name }}-{{ toJson .set | sha256sum | trunc 10 }}
{{- end }}
{{/* The pod is the same however it is rolled out. */}}
{{- define "idp-service.pod" -}}
metadata:
  # The release name in the metrics is what lets a release be judged on its own.
  labels: {app: {{ .Release.Name }}, idp/release: {{ .Values.release | quote }}}
spec:
  serviceAccountName: {{ .Release.Name }}
  automountServiceAccountToken: false
  {{- with .Values.pullSecret }}
  imagePullSecrets: [{name: {{ . }}}]
  {{- end }}
  securityContext: {runAsNonRoot: true, seccompProfile: {type: RuntimeDefault}}
  topologySpreadConstraints:
    - maxSkew: 1
      topologyKey: kubernetes.io/hostname
      whenUnsatisfiable: ScheduleAnyway
      labelSelector: {matchLabels: {app: {{ .Release.Name }}}}
  containers:
    - name: app
      image: {{ required "image is required" .Values.image }}
      ports: [{name: http, containerPort: 8080}]
      env:
        {{- $env := .Values.env | default dict }}
        {{- range $name, $value := $env }}
        - {name: {{ $name }}, value: {{ $value | quote }}}
        {{- end }}
        {{- if not (hasKey $env "OTEL_EXPORTER_OTLP_ENDPOINT") }}
        - {name: OTEL_EXPORTER_OTLP_ENDPOINT, value: {{ .Values.telemetry | quote }}}
        {{- end }}
      {{- with .Values.secrets }}
      envFrom: [{secretRef: {name: {{ include "idp-service.secretName" (dict "root" $ "set" .) }}}}]
      {{- end }}
      resources: {{ toJson .Values.resources }}
      securityContext:
        allowPrivilegeEscalation: false
        readOnlyRootFilesystem: true
        capabilities: {drop: [ALL]}
      startupProbe: {httpGet: {path: /startupz, port: http}, periodSeconds: 2, failureThreshold: 30}
      livenessProbe: {httpGet: {path: /livez, port: http}, periodSeconds: 10}
      readinessProbe: {httpGet: {path: /readyz, port: http}, periodSeconds: 3}
      lifecycle: {preStop: {sleep: {seconds: 5}}}
{{- end }}
