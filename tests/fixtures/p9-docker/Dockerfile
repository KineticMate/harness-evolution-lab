FROM docker.io/library/python@sha256:62dfff558065d2b648ff3cf8e22c3222b92f21d68006d2f3b6e3201260407f14
COPY --chmod=0555 verify_reference.py /usr/bin/verify-reference
USER 65534:65534
CMD ["verify-reference"]
