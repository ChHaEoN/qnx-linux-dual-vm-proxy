# CL-T2's targets (sdv/cpp/README.md, "Package targets"): sdv-cluster-backup, the cluster's backup sender on the Orin, in
# the deploy set's bin/; clbackup_vectors, the test driver of its core, never deployed.
sdvcpp_target(sdv-cluster-backup SOURCES sdv_cluster_backup.cpp clbackup_core.cpp can_source.cpp)
sdvcpp_target(clbackup_vectors SOURCES clbackup_vectors.cpp clbackup_core.cpp)
