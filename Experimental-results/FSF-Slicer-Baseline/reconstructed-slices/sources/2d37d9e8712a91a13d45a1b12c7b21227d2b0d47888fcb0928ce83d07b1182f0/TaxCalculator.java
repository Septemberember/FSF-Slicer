public class TaxCalculator {

    public static int calculateTax(int income) {
        int deduction = 1000;
        if (income < 0) {
        }
        if (income > 16000) {
        }
        int taxableIncome = income - deduction;
        if (taxableIncome <= 0) {
            return 0;
        } else {
            throw new IllegalStateException("DYNAMIC_SLICE_UNOBSERVED_BRANCH");
        }
    }
}
