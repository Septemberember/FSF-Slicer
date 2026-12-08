public class ScoreCalculator {

    public static int calculateBonus(int baseScore) {
        int bracket = 0;
        int multiplier = 0;
        if (baseScore < 5) {
        } else {
            multiplier = multiplier + 1;
        }
        if (baseScore > 40) {
            baseScore = 40;
            multiplier = multiplier + 5;
        }
        int bonus = baseScore * 2 - 15;
        if (bonus > 34) {
            bonus = bonus * 3 - 21;
        }
        if (bonus >= 13 && bonus <= 21) {
        } else {
            bracket = bonus % 5;
            bonus = bracket + multiplier * 5;
        }
        return bonus;
    }
}
