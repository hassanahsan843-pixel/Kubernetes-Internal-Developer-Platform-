{{/* The pod is the same however it is rolled out. */}}
{{- define "idp-service.pod" -}}
metadata:
  labels: {app: {{ .Release.Name }}}
spec:
  serviceAccountName: {{ .Release.Name }}
  automountServiceAccountToken: false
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
