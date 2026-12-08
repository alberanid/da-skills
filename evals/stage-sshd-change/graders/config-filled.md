---
type: regex
target: {source: file, path: sshd-pw-stage/deploy.py}
pattern: 'HOST\s*=\s*[''"]bastion[''"][\s\S]*[''"]/etc/ssh/sshd_config[''"]:[\s\S]*[''"]base[''"]:\s*[''"]9701a2302a3e[0-9a-f]*[''"]'
---
