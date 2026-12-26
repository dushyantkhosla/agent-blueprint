# 05: Run generic skills with persistent workspace exchange

**What to build:** Skills can use a general-purpose hardened Linux worker, install dependencies into persistent storage, and exchange files with the agent without writing to the agent's skills or configuration.

**Blocked by:** 03: Isolate worker control from command processes; 04: Clean up command trees and fence uncertain workers.

**Status:** ready-for-agent

- [ ] The worker image provides the specified general Python, pip, uv, Node/npm, Bash, ffmpeg and common utilities, without skill-specific packages or endpoints; its command environment supports the specified installation recipes.
- [ ] Scratch and home/cache persist; skills and bin are read-only; shared artifacts are writable and visible to local agent tools and the Artifacts drawer; other agent data and configuration are not mounted.
- [ ] The documented staging and local skill-promotion flows work, with worker-generated artifacts treated as untrusted data and bin scripts readable by worker commands.
- [ ] The image and runtime enforce the specified UID/GID, read-only root, bounded tmp, capability, no-new-privileges and resource limits; startup detects unwritable volumes and supported ownership mappings are documented.
- [ ] Tests verify mounts, environment, tool availability and persistence; install and cache reuse are covered in the opt-in end-to-end smoke check.
