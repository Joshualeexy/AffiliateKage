#!/usr/bin/env bash
# ==============================================================================
# AffiliateKage - Download SDXL Model Checkpoint for ComfyUI
# ==============================================================================

set -e

CHECKPOINTS_DIR="$HOME/comfyui/ComfyUI/models/checkpoints"
mkdir -p "$CHECKPOINTS_DIR"

GREEN='\033[0;32m'
BLUE='\033[0;34m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
NC='\033[0m'

MODEL_FILE="juggernautXL_ragnarok.safetensors"
TARGET_PATH="${CHECKPOINTS_DIR}/${MODEL_FILE}"

# Recommended Hugging Face URL for Juggernaut XL Ragnarok
HF_URL="https://huggingface.co/Granddyser/Juggernaut_XL_Ragnarok/resolve/main/juggernautXL_ragnarokBy.safetensors"

echo -e "${BLUE}=== AffiliateKage ComfyUI Model Downloader ===${NC}"
echo -e "Destination: ${TARGET_PATH}"

if [ -f "$TARGET_PATH" ]; then
    SIZE=$(du -h "$TARGET_PATH" | cut -f1)
    echo -e "${GREEN}Model already exists: ${TARGET_PATH} (${SIZE})${NC}"
    exit 0
fi

echo -e "${YELLOW}Downloading ${MODEL_FILE} (~7.1 GB)...${NC}"
echo -e "This is the default SDXL photorealistic checkpoint required by services/workflow.json."
echo ""

curl -L --retry 5 --retry-delay 3 -C - --progress-bar -o "$TARGET_PATH" "$HF_URL"

if [ -f "$TARGET_PATH" ]; then
    SIZE=$(du -h "$TARGET_PATH" | cut -f1)
    echo -e "${GREEN}✓ Successfully downloaded ${MODEL_FILE} (${SIZE}) to ${CHECKPOINTS_DIR}!${NC}"
else
    echo -e "${RED}Download failed. Please check your internet connection.${NC}"
    exit 1
fi
