Run commands in Docker Compose

If OpenCloud runs with Docker Compose, run maintenance commands inside the OpenCloud container:

docker compose exec opencloud opencloud <command>

For one-off commands, you can also use:

docker compose run --rm opencloud opencloud <command>

Storage path

The --basepath (-p) option is required by storage, revision, and trash commands. It must point to the storage provider path as seen from inside the OpenCloud container.

For Docker Compose deployments, the default path is usually:

/var/lib/opencloud/storage/users

Example:

docker compose exec opencloud opencloud backup consistency -p /var/lib/opencloud/storage/users

If your deployment uses a custom storage path, replace /var/lib/opencloud/storage/users with the path configured for your storage backend.
Storage
Check storage consistency

Checks the storage for inconsistencies such as orphaned blobs, missing blobs, missing nodes, missing links, missing files, missing or malformed metadata, and invalid parent-child relationships.

opencloud backup consistency -p /var/lib/opencloud/storage/users

To return a non-zero exit code when inconsistencies are found:

opencloud backup consistency -p /var/lib/opencloud/storage/users --fail

Run this command after storage-related incidents, manual file-system changes, migrations, restores, or when users report missing or misplaced files.
Purge expired trash-bin items

opencloud storage-users trash-bin purge-expired

The purge behavior can be configured with these environment variables:

STORAGE_USERS_PURGE_TRASH_BIN_USER_ID
STORAGE_USERS_PURGE_TRASH_BIN_PERSONAL_DELETE_BEFORE
STORAGE_USERS_PURGE_TRASH_BIN_PROJECT_DELETE_BEFORE

By default, the delete-before values are 720h, which equals 30 days.
List trash-bin items of a space

opencloud storage-users trash-bin list <space-id>

Restore trash-bin items

Restore all trash-bin items for a space:

opencloud storage-users trash-bin restore-all <space-id>

Restoring is only possible to the original location. The behavior when the target name already exists can be configured with the available restore options: skipping, replacing, or keeping both items.
Uploads

The opencloud storage-users uploads sessions command lists and manages upload sessions. Flags can be combined to filter sessions by state.
List upload sessions

List all sessions:

opencloud storage-users uploads sessions

List sessions that are not expired and not currently processing:

opencloud storage-users uploads sessions --expired=false --processing=false

To print output as JSON:

opencloud storage-users uploads sessions --expired=false --processing=false --json

Clean expired uploads

Expired uploads are not removed automatically and accumulate storage over time.

First, review which sessions would be removed:

opencloud storage-users uploads sessions --expired=true

Then remove them:

opencloud storage-users uploads sessions --expired=true --clean

Resume failed upload processing

Resume uploads that are not currently processing and are not marked as virus infected:

opencloud storage-users uploads sessions --processing=false --has-virus=false --resume

Use --restart instead of --resume if processing should restart from the beginning rather than continue from the last completed step:

opencloud storage-users uploads sessions --processing=false --has-virus=false --restart

Roles
List unified roles

Lists unified roles and their IDs. Useful when a configuration or documentation step requires a role ID.

opencloud graph list-unified-roles



Standard Upgrade Guide

This guide provides the standard steps to upgrade OpenCloud for both docker and docker compose
Stop OpenCloud

Stop the currently running OpenCloud instance:

    docker
    docker compose

docker stop opencloud

Back Up Configuration and Data

    Using Bind Mounts
    Using Named Volumes

If your configuration and data are stored in directories on the host, create a copy of these directories.

Example:

cp -a /mnt/opencloud/config /mnt/opencloud/config-backup
cp -a /mnt/opencloud/data /mnt/opencloud/data-backup

Replace the paths with the directories used by your deployment.
Update the opencloud-compose Checkout

If you use the opencloud-compose repository, update your local copy of the repository.

cd /opencloud-compose
git pull

Skip this step if you run OpenCloud with plain Docker.
Stop OpenCloud

Stop the currently running OpenCloud instance.

    Docker Compose
    Docker

docker compose stop

Pull the new OpenCloud image

Pull the image that matches the release channel you use:

    opencloudeu/opencloud-rolling:{tag} for rolling releases
    opencloudeu/opencloud:{tag} for stable releases

Replace {tag} with the image tag for the version you want to install. Available tags are listed on Docker Hub.

docker pull opencloudeu/opencloud-rolling:{tag}

Verify Configuration Changes

If upgrading from an older release, check for required configuration changes:
Open a Temporary OpenCloud Container

Open a shell in a temporary OpenCloud container and mount your OpenCloud configuration directory or configuration volume to /etc/opencloud.

    Using Named Volumes
    Using Bind Mounts

docker run --rm -it --entrypoint /bin/sh -v "<opencloud-config-volume>:/etc/opencloud" opencloudeu/opencloud (or opencloud-rolling):"version-tag"

Replace <opencloud-config-volume> with the Docker volume or bind mount that contains your OpenCloud configuration.
Generate the Configuration Diff

Inside the temporary container, run:

opencloud init --diff

If you see no changes, your config is up to date, no further action is needed.
init -diff

In that case, exit the temporary container and start OpenCloud.

Otherwise, update your opencloud.yaml file accordingly and apply the patch.

Example output:

diff -u /etc/opencloud/opencloud.yaml /etc/opencloud/opencloud.yaml.tmp
--- /etc/opencloud/opencloud.yaml
+++ /etc/opencloud/opencloud.yaml.tmp
@@ -90,6 +90,9 @@
 sharing:
   events:
     tls_insecure: false
+service_account:
+  service_account_id: 00000000-0000-0000-0000-000000000000
+  service_account_secret: example-service-account-secret
 storage_users:
   events:
     tls_insecure: false

diff written to /etc/opencloud/opencloud.config.patch

The command creates the following patch file:

/etc/opencloud/opencloud.config.patch

Apply the Configuration Patch

Change to the configuration directory:

cd /etc/opencloud

Verify that the patch file was created:

ls

Example output:

banned-password-list.txt
csp.yaml
opencloud.config.patch
opencloud.yaml
opencloud.yaml.2026-05-19-15-45-44.backup

Test the patch before applying it:

patch --dry-run opencloud.yaml < opencloud.config.patch

Expected output:

checking file opencloud.yaml

Apply the patch:

patch opencloud.yaml < opencloud.config.patch

Expected output:

patching file opencloud.yaml

Verify that the following configuration entries exist in opencloud.yaml:

service_account:
  service_account_id: 00000000-0000-0000-0000-000000000000
  service_account_secret: example-service-account-secret

Exit the Temporary Container

Exit the temporary container after applying the configuration patch.

exit

Start OpenCloud with updated image

    docker
    docker compose

docker run \
--name opencloud \
--rm \
-it \
-p 9200:9200 \
-v $HOME/opencloud/opencloud-config:/etc/opencloud \
-v $HOME/opencloud/opencloud-data:/var/lib/opencloud \
-e OC_INSECURE=true \
-e PROXY_HTTP_ADDR=0.0.0.0:9200 \
-e OC_URL=https://localhost:9200 \
opencloudeu/opencloud-rolling:{tag}