#!/bin/bash
# =============================================================================
# TRACE-TEL — Offline Bundle Exporter
# =============================================================================
# Saves all 4 Docker images to .tar.gz, bundles with .env.example, README,
# and startup scripts into a single trace-tel-offline-bundle.tar.gz for
# USB / air-gap distribution to isolated investigation machines.
#
# Usage:
#   chmod +x scripts/export_offline_bundle.sh
#   ./scripts/export_offline_bundle.sh
#
# Output:
#   trace-tel-offline-bundle.tar.gz  (~2–4 GB depending on base images)
#
# To deploy on the target machine:
#   tar -xzf trace-tel-offline-bundle.tar.gz
#   cd trace-tel-offline-bundle
#   ./load_images.sh
#   cp .env.example .env  # then edit .env
#   cd docker && docker compose up -d
# =============================================================================

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

BUNDLE_NAME="trace-tel-offline-bundle"
BUNDLE_DIR="$ROOT_DIR/$BUNDLE_NAME"
OUTPUT_ARCHIVE="$ROOT_DIR/${BUNDLE_NAME}.tar.gz"

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
CYAN='\033[0;36m'
NC='\033[0m'

echo ""
echo -e "${CYAN}╔══════════════════════════════════════════╗${NC}"
echo -e "${CYAN}║  TRACE-TEL  Offline Bundle Exporter      ║${NC}"
echo -e "${CYAN}╚══════════════════════════════════════════╝${NC}"
echo ""

# -----------------------------------------------------------------------------
# Verify Docker is available
# -----------------------------------------------------------------------------
if ! command -v docker &>/dev/null; then
    echo -e "${RED}ERROR: docker not found. Install Docker and try again.${NC}"
    exit 1
fi

# -----------------------------------------------------------------------------
# Verify images exist (must have run docker compose build first)
# -----------------------------------------------------------------------------
IMAGES=(
    "trace-tel-backend:latest"
    "trace-tel-frontend:latest"
    "postgis/postgis:16-3.4"
    "maptiler/tileserver-gl:v4.4.9"
)

echo -e "${YELLOW}Verifying Docker images...${NC}"
for img in "${IMAGES[@]}"; do
    if ! docker image inspect "$img" &>/dev/null; then
        echo -e "${RED}  ERROR: Image '$img' not found locally.${NC}"
        echo -e "${YELLOW}  Run 'cd docker && docker compose build' first, then re-run this script.${NC}"
        exit 1
    fi
    echo -e "${GREEN}  ✓ $img${NC}"
done

# -----------------------------------------------------------------------------
# Create staging directory
# -----------------------------------------------------------------------------
echo ""
echo -e "${YELLOW}Creating bundle staging directory...${NC}"
rm -rf "$BUNDLE_DIR"
mkdir -p "$BUNDLE_DIR"

# -----------------------------------------------------------------------------
# Save all 4 Docker images into a single tar.gz
# -----------------------------------------------------------------------------
IMAGES_TAR="$BUNDLE_DIR/docker-images.tar.gz"
echo -e "${YELLOW}Saving Docker images (this may take several minutes)...${NC}"
docker save "${IMAGES[@]}" | gzip > "$IMAGES_TAR"
echo -e "${GREEN}  ✓ Docker images saved to docker-images.tar.gz${NC}"

# -----------------------------------------------------------------------------
# Bundle deployment assets
# -----------------------------------------------------------------------------
echo -e "${YELLOW}Bundling deployment assets...${NC}"

cp "$ROOT_DIR/.env.example"       "$BUNDLE_DIR/.env.example"
cp "$ROOT_DIR/README.md"          "$BUNDLE_DIR/README.md"
cp -r "$ROOT_DIR/docker"          "$BUNDLE_DIR/docker"

# Write load_images.sh helper script
cat > "$BUNDLE_DIR/load_images.sh" <<'EOF'
#!/bin/bash
# Load all TRACE-TEL Docker images from the bundled tar archive
set -e
echo "Loading Docker images from docker-images.tar.gz ..."
docker load < docker-images.tar.gz
echo "All images loaded. Next steps:"
echo "  1. cp .env.example .env"
echo "  2. Edit .env — change JWT_SECRET to a strong random value"
echo "  3. cd docker && docker compose up -d"
echo ""
echo "Service URLs after startup:"
echo "  Frontend:  http://localhost:3000"
echo "  Backend:   http://localhost:8000"
echo "  API Docs:  http://localhost:8000/api/docs"
EOF
chmod +x "$BUNDLE_DIR/load_images.sh"

echo -e "${GREEN}  ✓ Deployment assets copied${NC}"

# -----------------------------------------------------------------------------
# Write a manifest listing image digests for chain-of-custody
# -----------------------------------------------------------------------------
MANIFEST="$BUNDLE_DIR/BUNDLE_MANIFEST.txt"
{
    echo "TRACE-TEL Offline Bundle Manifest"
    echo "Generated: $(date -u +'%Y-%m-%dT%H:%M:%SZ')"
    echo "Host: $(hostname)"
    echo ""
    echo "Docker Image Digests:"
    for img in "${IMAGES[@]}"; do
        DIGEST=$(docker image inspect "$img" --format '{{index .RepoDigests 0}}' 2>/dev/null || echo "local-build")
        echo "  $img  ->  $DIGEST"
    done
    echo ""
    echo "Archive SHA-256:"
    shasum -a 256 "$IMAGES_TAR"
} > "$MANIFEST"
echo -e "${GREEN}  ✓ Bundle manifest written to BUNDLE_MANIFEST.txt${NC}"

# -----------------------------------------------------------------------------
# Create final archive
# -----------------------------------------------------------------------------
echo -e "${YELLOW}Creating final archive: ${BUNDLE_NAME}.tar.gz ...${NC}"
cd "$ROOT_DIR"
tar -czf "$OUTPUT_ARCHIVE" "$BUNDLE_NAME/"
rm -rf "$BUNDLE_DIR"

ARCHIVE_SIZE=$(du -sh "$OUTPUT_ARCHIVE" | cut -f1)
ARCHIVE_SHA256=$(shasum -a 256 "$OUTPUT_ARCHIVE" | awk '{print $1}')

echo ""
echo -e "${CYAN}═══════════════════════════════════════════════${NC}"
echo -e "${GREEN}  Bundle created successfully!${NC}"
echo ""
echo -e "  File:    ${CYAN}$OUTPUT_ARCHIVE${NC}"
echo -e "  Size:    ${ARCHIVE_SIZE}"
echo -e "  SHA-256: ${ARCHIVE_SHA256}"
echo ""
echo -e "${YELLOW}  Record the SHA-256 hash above for chain-of-custody documentation.${NC}"
echo -e "${CYAN}═══════════════════════════════════════════════${NC}"
echo ""
