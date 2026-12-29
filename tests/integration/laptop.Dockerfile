FROM python:3.12-slim
RUN apt-get update -qq && apt-get install -y -qq --no-install-recommends openssh-client >/dev/null
RUN useradd -m me && mkdir -m 700 /home/me/.ssh && ssh-keygen -q -t ed25519 -N '' -f /home/me/.ssh/id_ed25519 && printf 'Host *\n  StrictHostKeyChecking accept-new\n' > /home/me/.ssh/config && mkdir /home/me/.claude && chown -R me /home/me
USER me
ENV PATH=/home/me/.local/bin:/usr/local/bin:/usr/bin:/bin
CMD ["sleep", "infinity"]
