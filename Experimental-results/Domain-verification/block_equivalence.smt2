; benchmark generated from python API
(set-info :status unknown)
(declare-fun x () (_ BitVec 32))
(assert
 (let ((?x14 (bvmul (bvneg (bvsdiv (ite (bvsgt x (_ bv0 32)) (bvneg x) x) (_ bv128 32))) (_ bv64 32))))
 (let ((?x20 (bvsub ?x14 (bvsdiv (bvsrem (ite (bvsgt x (_ bv0 32)) (bvneg x) x) (_ bv128 32)) (_ bv2 32)))))
 (let ((?x23 (ite (bvsle (ite (bvsgt x (_ bv0 32)) (bvneg x) x) (_ bv4294967168 32)) ?x20 (bvsdiv (bvneg (ite (bvsgt x (_ bv0 32)) (bvneg x) x)) (_ bv2 32)))))
 (let (($x30 (and (distinct ?x23 (bvneg (bvsdiv (ite (bvsgt x (_ bv0 32)) (bvneg x) x) (_ bv2 32)))) true)))
 (or (bvsgt (ite (bvsgt x (_ bv0 32)) (bvneg x) x) (_ bv0 32)) (bvsgt (bvsrem (ite (bvsgt x (_ bv0 32)) (bvneg x) x) (_ bv128 32)) (_ bv0 32)) (bvsle (bvsrem (ite (bvsgt x (_ bv0 32)) (bvneg x) x) (_ bv128 32)) (_ bv4294967168 32)) (bvslt ?x14 (_ bv0 32)) $x30))))))
(check-sat)
