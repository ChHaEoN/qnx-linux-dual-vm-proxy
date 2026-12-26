# Every container runs on the host's network: no CNI plugin is built for the image.
DEPENDS:remove = "cni"
