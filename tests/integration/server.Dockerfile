# A stand-in for a freshly rented server: systemd and SSH, nothing else.
ARG BASE=debian:12
FROM ${BASE}
RUN if command -v apt-get; then apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends systemd systemd-sysv openssh-server sudo iproute2 ca-certificates curl; \
    else dnf install -y -q systemd openssh-server sudo iproute procps-ng ca-certificates; fi; \
    chmod 400 /etc/shadow; sed -i '/pam_loginuid/d' /etc/pam.d/sshd; `# containers have no audit access` \
    ssh-keygen -A; (systemctl enable ssh || systemctl enable sshd); \
    useradd -m -s /bin/bash dev; echo 'dev ALL=(ALL) NOPASSWD: ALL' > /etc/sudoers.d/dev; \
    useradd -m -s /bin/bash pw; echo 'pw ALL=(ALL) ALL' > /etc/sudoers.d/pw
STOPSIGNAL SIGRTMIN+3
CMD ["/bin/sh", "-c", "mount -o remount,rw /sys/fs/cgroup; exec /sbin/init"]
