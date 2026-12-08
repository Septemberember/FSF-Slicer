public class LeapYear_Mutant4 {

    public static boolean isLeapYear(int year) {
        boolean leap = false;
        if (year % 4 == 0) {
            if (year % 100 == 0) {
            } else
                leap = true;
        }
        return leap;
    }
}
