{{/* Call with (dict "root" $ "name" "api" "image" ... "command" [...] "keys" bool ...) */}}
{{- define "idp-platform.container" -}}
name: {{ .name }}
image: {{ .image }}
{{- with .command }}
command: {{ toJson . }}
{{- end }}
resources: {{ toJson .resources }}
securityContext:
  allowPrivilegeEscalation: false
  readOnlyRootFilesystem: true
  capabilities: {drop: [ALL]}
volumeMounts:
  - {name: tmp, mountPath: /tmp}
  {{- if eq .name "worker" }}
  - {name: scanner, mountPath: /var/lib/idp-scanner}
  {{- end }}
{{- end }}
{{- define "idp-platform.podSpec" -}}
automountServiceAccountToken: false
{{- with .Values.pullSecret }}
imagePullSecrets: [{name: {{ . }}}]
{{- end }}
enableServiceLinks: false  # their variables would start with IDP_PLATFORM_
securityContext: {runAsNonRoot: true, seccompProfile: {type: RuntimeDefault}}
volumes:
  - {name: tmp, emptyDir: {sizeLimit: 512Mi}}
  - {name: scanner, emptyDir: {sizeLimit: 2Gi}}  # known vulnerabilities, only filled by the worker
{{- end }}
{{/* The whole Secret except the database owner's address. */}}
{{- define "idp-platform.env" -}}
envFrom: [{secretRef: {name: {{ .Values.secretName }}}}]
env:
  - {name: IDP_MIGRATION_URL, value: ""}  # overrides the owner's address from the Secret
  - {name: IDP_PUBLIC_URL, value: {{ .Values.settings.IDP_PUBLIC_URL | default (printf "https://%s" .Values.hostname) | quote }}}
  - {name: IDP_SCANNER_CACHE, value: /var/lib/idp-scanner}
  {{- range $name, $value := omit .Values.settings "IDP_PUBLIC_URL" }}
  - {name: {{ $name }}, value: {{ $value | quote }}}
  {{- end }}
{{- end }}
