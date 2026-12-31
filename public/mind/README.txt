model.bin and vocab.txt: potion-base-4M by Minish Lab (https://huggingface.co/minishlab/potion-base-4M), MIT License,
quantized to 8 bits. Layout of model.bin: one float32 scale per token, then 128 int8 values per token.
Used by src/js/mind.ts for on-device search by meaning.
