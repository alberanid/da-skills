---
type: regex
target: {source: file, path: sshd-pw-stage/deploy.py}
pattern: '[''"]validate[''"]:\s*\[\s*[''"](?:/usr/sbin/)?sshd[''"],\s*[''"]-t[''"],\s*[''"]-f[''"],\s*[''"]%s[''"]\s*\]'
---
