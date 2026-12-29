/*
 * PS Vita raw blocks (rawfix.c): POPS's disc block reader keeps the sector it
 * wants in s6; pass it to raw_decode() as the fourth argument.
 */
	.set noreorder
	.text
	.globl raw_decode_entry
	.ent raw_decode_entry
raw_decode_entry:
	j	raw_decode
	move	$7, $22
	.end raw_decode_entry
