/*
 * setjmp/longjmp for the savestate prototype (no libc here).
 * Context: s0-s7 fp sp ra gp, FPU f20-f31, fcr31 = 25 words (SS_CTX_WORDS 32).
 */
	.set noreorder
	.set noat
	.text

	.global ss_setjmp
	.ent ss_setjmp
ss_setjmp:
	sw	$16, 0($4)
	sw	$17, 4($4)
	sw	$18, 8($4)
	sw	$19, 12($4)
	sw	$20, 16($4)
	sw	$21, 20($4)
	sw	$22, 24($4)
	sw	$23, 28($4)
	sw	$30, 32($4)
	sw	$29, 36($4)
	sw	$31, 40($4)
	sw	$28, 44($4)
	swc1	$f20, 48($4)
	swc1	$f21, 52($4)
	swc1	$f22, 56($4)
	swc1	$f23, 60($4)
	swc1	$f24, 64($4)
	swc1	$f25, 68($4)
	swc1	$f26, 72($4)
	swc1	$f27, 76($4)
	swc1	$f28, 80($4)
	swc1	$f29, 84($4)
	swc1	$f30, 88($4)
	swc1	$f31, 92($4)
	cfc1	$8, $31
	sw	$8, 96($4)
	jr	$31
	move	$2, $0
	.end ss_setjmp

	.global ss_longjmp
	.ent ss_longjmp
ss_longjmp:
	lw	$8, 96($4)
	ctc1	$8, $31
	lwc1	$f20, 48($4)
	lwc1	$f21, 52($4)
	lwc1	$f22, 56($4)
	lwc1	$f23, 60($4)
	lwc1	$f24, 64($4)
	lwc1	$f25, 68($4)
	lwc1	$f26, 72($4)
	lwc1	$f27, 76($4)
	lwc1	$f28, 80($4)
	lwc1	$f29, 84($4)
	lwc1	$f30, 88($4)
	lwc1	$f31, 92($4)
	lw	$16, 0($4)
	lw	$17, 4($4)
	lw	$18, 8($4)
	lw	$19, 12($4)
	lw	$20, 16($4)
	lw	$21, 20($4)
	lw	$22, 24($4)
	lw	$23, 28($4)
	lw	$30, 32($4)
	lw	$29, 36($4)
	lw	$31, 40($4)
	lw	$28, 44($4)
	bnez	$5, 1f
	move	$2, $5
	li	$2, 1
1:	jr	$31
	nop
	.end ss_longjmp

/*
 * ss_wait_jump(sema, ctx): wait for the restore thread, then longjmp.
 * Touches no stack: popsmain's stack is being overwritten meanwhile.
 */
	.global ss_wait_jump
	.ent ss_wait_jump
ss_wait_jump:
	move	$16, $5
	li	$5, 1
	jal	sceKernelWaitSema
	move	$6, $0
	move	$4, $16
	j	ss_longjmp
	li	$5, 1
	.end ss_wait_jump

/*
 * Menu trampolines (menu.c).
 *
 * ss_add_tramp replaces the menu init's last jal add_item: pass the init's
 * sp as a3 and tail-call ss_add_c.
 */
	.global ss_add_tramp
	.ent ss_add_tramp
ss_add_tramp:
	j	ss_add_c
	move	$7, $29
	.end ss_add_tramp

/*
 * ss_xtramp is jumped to (not called) from the main-item case when X hits
 * a state it does not know, a0 = state.  Keep every caller-saved register,
 * then continue after the switch with v0 = the lui value POPS had there.
 * v1 is dead there (the next instruction loads it).
 */
	.global ss_xtramp
	.ent ss_xtramp
ss_xtramp:
	addiu	$29, $29, -80
	sw	$1, 0($29)
	sw	$4, 4($29)
	sw	$5, 8($29)
	sw	$6, 12($29)
	sw	$7, 16($29)
	sw	$8, 20($29)
	sw	$9, 24($29)
	sw	$10, 28($29)
	sw	$11, 32($29)
	sw	$12, 36($29)
	sw	$13, 40($29)
	sw	$14, 44($29)
	sw	$15, 48($29)
	sw	$24, 52($29)
	sw	$25, 56($29)
	sw	$31, 60($29)
	mfhi	$8
	sw	$8, 64($29)
	mflo	$8
	jal	ss_x_c
	sw	$8, 68($29)
	lw	$8, 64($29)
	mthi	$8
	lw	$8, 68($29)
	mtlo	$8
	lw	$1, 0($29)
	lw	$4, 4($29)
	lw	$5, 8($29)
	lw	$6, 12($29)
	lw	$7, 16($29)
	lw	$8, 20($29)
	lw	$9, 24($29)
	lw	$10, 28($29)
	lw	$11, 32($29)
	lw	$12, 36($29)
	lw	$13, 40($29)
	lw	$14, 44($29)
	lw	$15, 48($29)
	lw	$24, 52($29)
	lw	$25, 56($29)
	lw	$31, 60($29)
	addiu	$29, $29, 80
	lui	$3, %hi(g_x_v0)
	lw	$2, %lo(g_x_v0)($3)
	lui	$3, %hi(g_x_end)
	lw	$3, %lo(g_x_end)($3)
	jr	$3
	nop
	.end ss_xtramp
